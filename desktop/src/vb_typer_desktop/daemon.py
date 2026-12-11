"""Núcleo do ditado: atalho, gravação, job na API e inserção no ponto do cursor."""

from __future__ import annotations

import contextlib
import json
import signal
import sys
import threading
import time

from vb_typer_desktop import compress, connection, preferences, updater, updates
from vb_typer_desktop.api import ApiClient, ApiError, Job
from vb_typer_desktop.audio import (
    MAX_AUDIO_SECONDS,
    AudioError,
    Recorder,
    repair_interrupted_wav_header,
    validate_wav,
)
from vb_typer_desktop.geometry import Rect, indicator_rect
from vb_typer_desktop.hotkey import HotkeyState
from vb_typer_desktop.notify import notify as default_notify
from vb_typer_desktop.platform import Platform, get_platform
from vb_typer_desktop.preferences import Preferences
from vb_typer_desktop.profile_switch import (
    DEFAULT_HOTKEYS,
    PROFILE_DEFAULT,
    STEPS,
    bindings,
    next_profile,
)
from vb_typer_desktop.text_guards import apply_guard
from vb_typer_desktop.ui import open_ui

POLL_INTERVAL_S = 0.15
# A consulta cresce até aqui quando o job demora: sem martelar o servidor, mas
# sem os 700 ms que a interface web usa (o texto precisa chegar logo).
POLL_MAX_INTERVAL_S = 0.7
JOB_TIMEOUT_S = 180.0
# De quanto em quanto tempo conferimos a versão das configurações, para o que
# for mudado na web (modelo, idioma, perfil, atalhos) valer aqui em segundos.
SETTINGS_POLL_S = 2.0
# Quanto tempo a pílula do perfil fica no indicador depois do atalho.
PROFILE_FLASH_S = 1.6
# A pílula do perfil é mais larga que o painel normal para caber o nome.
PROFILE_BADGE_WIDTH = 200
# Aviso de que o ditado repetia o que já estava escrito (nada é inserido).
NOTHING_FLASH_S = 2.0
MODES = ("literal", "smart")
INSERTED_FLASH_S = 1.2
ERROR_FLASH_S = 3.0
INDICATOR_REFRESH_S = 0.25


class Cancelled(RuntimeError):
    """Cancelamento pedido pelo usuário: nada deve ser inserido."""


class Daemon:
    """Um job por vez: atalho → gravação → transcrição → inserção."""

    def __init__(
        self,
        api: ApiClient,
        platform: Platform | None = None,
        model: str = "",
        language: str = "",
        mode: str = "",
        notify_fn=None,
        open_ui_fn=None,
        preferences: Preferences | None = None,
        poll_interval: float = POLL_INTERVAL_S,
        job_timeout: float = JOB_TIMEOUT_S,
    ) -> None:
        self.api = api
        self.platform = platform or get_platform()
        self.model = model
        self.language = language
        self.preferences = preferences or Preferences()
        self._notify_fn = notify_fn or default_notify
        self._open_ui_fn = open_ui_fn or self._default_open_ui
        self.poll_interval = poll_interval
        self.job_timeout = job_timeout
        self.mode = mode
        self.mode_current = ""
        self.profile_current = ""
        # Escolhas do servidor que a bandeja mostra e edita (modelo e revisão).
        self.smart_model = ""
        self.models: list[str] = []
        self.smart_models: list[str] = []
        self.settings_version = ""
        # Atualização do cliente: checada ao iniciar e a cada 6 h.
        self.update_info: updates.UpdateInfo | None = None
        self.restart_requested = False
        self._update_notified = ""
        # Troca temporária por atalho: não altera o padrão do backend.
        self.profile_override = ""
        self.hotkeys: dict[str, str] = dict(DEFAULT_HOTKEYS)
        self.combo_watcher = None
        self._combo_warned = ""
        self.profiles: list[dict] = []
        self.job_phase = ""
        self.state = HotkeyState()
        self.lock = threading.RLock()
        self.busy = False
        self.paused = False
        self.watcher = None
        self.recorder: Recorder | None = None
        self.target_window: int | None = None
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.worker: threading.Thread | None = None
        self.capture_timer: threading.Timer | None = None
        self.last_transcript = ""
        self.quitting = False
        self._settings_ready = False
        self._model_rejected = ""
        self._prefs_stamp = self._preferences_stamp()
        self._flash_until = 0.0
        self._flash_phase = "idle"
        self._flash_message = ""
        self._flash_detail = ""
        self._indicator_cache: tuple[float, str, Rect | None] = (0.0, "idle", None)
        self._apply_typing()

    def _apply_typing(self) -> None:
        """Leva o ritmo de inserção das preferências para o adaptador da plataforma."""
        configure = getattr(self.platform, "configure_typing", None)
        if configure is None:
            return
        configure(self.preferences.typing_batch, self.preferences.typing_delay)

    # ------------------------------------------------------------------ estado

    @property
    def current_mode(self) -> str:
        """Modo de transcrição vigente (o literal é o padrão)."""
        return self.mode_current or self.mode or "literal"

    @property
    def current_profile(self) -> str:
        """Perfil que o próximo ditado vai usar (a troca por atalho manda)."""
        return self.profile_override or self.profile_current

    @property
    def listening(self) -> bool:
        watcher = self.watcher
        return watcher is not None and bool(watcher.running)

    def _default_open_ui(self) -> bool:
        return open_ui(self.api.base_url)

    def _flash(self, phase: str, message: str, seconds: float, detail: str = "") -> None:
        """Marca um estado passageiro (inserido/erro/perfil) para o indicador."""
        self._flash_phase = phase
        self._flash_message = message
        self._flash_detail = detail
        self._flash_until = time.monotonic() + seconds

    def _phase(self) -> str:
        if self.recorder is not None:
            return "recording"
        if self.busy:
            return "processing"
        if time.monotonic() < self._flash_until:
            return self._flash_phase
        return "idle"

    def _notify(self, title: str, message: str, urgency: str = "normal") -> None:
        """Rotina vai para o indicador visual; o balão do sistema fica para o resto."""
        if urgency == "critical":
            self._flash("error", message, ERROR_FLASH_S)
            if self.preferences.shows_error_balloons:
                self._notify_fn(title, message, urgency)
        elif self.preferences.shows_routine_balloons:
            self._notify_fn(title, message, urgency)

    def _cancel_timer(self) -> None:
        if self.capture_timer is not None:
            self.capture_timer.cancel()
            self.capture_timer = None

    def _indicator_box(self, phase: str) -> Rect | None:
        """Onde desenhar o indicador; leva em conta a fase e as preferências."""
        if phase == "idle" or not self.preferences.shows_indicator:
            return None
        now = time.monotonic()
        cached_at, cached_phase, cached_box = self._indicator_cache
        if cached_phase == phase and now - cached_at < INDICATOR_REFRESH_S:
            return cached_box
        anchor = self.preferences.anchor
        target = self.target_window
        if anchor == "window" and target is None and phase == "profile":
            # A troca de perfil pode acontecer antes do primeiro ditado: ancora
            # na janela ativa para o nome aparecer de imediato.
            target = self.platform.active_window()
        window = self.platform.window_rect(target) if anchor == "window" else None
        pointer = self.platform.pointer_position() if anchor == "pointer" else None
        box = indicator_rect(
            anchor,
            self.preferences.position,
            self.preferences.size,
            window=window,
            screen=self.platform.screen_rect(),
            pointer=pointer,
            width=PROFILE_BADGE_WIDTH if phase == "profile" else None,
        )
        self._indicator_cache = (now, phase, box)
        return box

    def state_snapshot(self) -> dict:
        recording = self.recorder is not None
        phase = self._phase()
        snapshot = {
            "ok": True,
            "state": "recording" if recording else ("processing" if self.busy else "idle"),
            "dictating": self.listening,
            "recording": recording,
            "hidden": False,
            "phase": phase,
            "level": self.recorder.level if self.recorder is not None else 0,
            "mode": self.current_mode,
            "profile": self.current_profile,
            "profiles": self.profiles,
            # O que a bandeja edita e marca no menu (modelo e revisão).
            "model": self.model,
            "models": self.models,
            "smart_model": self.smart_model,
            "smart_models": self.smart_models,
            "language": self.language,
            "job_phase": self.job_phase,
            "update": {"version": self.update_info.version} if self.update_info else {},
        }
        if recording and self.preferences.shows_indicator and self.preferences.shape == "wave":
            get_waveform = getattr(self.recorder, "waveform", None)
            if callable(get_waveform):
                snapshot["waveform"] = get_waveform()
        if phase in ("inserted", "error", "profile", "nothing") and self._flash_message:
            snapshot["message"] = self._flash_message
            if phase == "profile" and self._flash_detail:
                snapshot["message_detail"] = self._flash_detail
        box = self._indicator_box(phase)
        if box is not None:
            snapshot["indicator"] = {
                "x": box.x,
                "y": box.y,
                "w": box.width,
                "h": box.height,
            }
        return snapshot

    # ------------------------------------------------------------------ atalho

    def on_modifier(self, group: str, pressed: bool) -> None:
        """Chamado pelo observador de plataforma, na thread dele."""
        action = self.state.feed(group, pressed)
        if action == "start":
            self.start_recording()
        elif action == "stop":
            self.stop_recording()

    def start_listener(self) -> None:
        if self.busy:
            raise RuntimeError("Aguarde o trabalho anterior encerrar antes de reiniciar.")
        self.platform.ensure_session()
        self.paused = False
        self.cancel.clear()
        if self.listening:
            return
        self.state = HotkeyState()
        self.watcher = self.platform.hotkey_watcher(self.on_modifier)
        self.watcher.start()
        self._start_combo_watcher()
        self._start_options_watcher()
        self._start_update_watcher()
        self._notify(
            "VB Typer ativo",
            "Segure Ctrl+Super para gravar; solte Ctrl ou Super para transcrever e inserir. "
            "Os atalhos de perfil estão em Configurações › Atalhos.",
        )

    def _start_options_watcher(self) -> None:
        """Lê a configuração de tempos em tempos, para a bandeja não ficar velha."""
        if getattr(self, "_options_thread", None) is not None:
            return
        thread = threading.Thread(target=self._watch_options, name="vb-typer-options", daemon=True)
        self._options_thread = thread
        thread.start()

    # ------------------------------------------------------------ atualização

    def _start_update_watcher(self) -> None:
        """Checa a versão publicada ao iniciar e a cada 6 h."""
        if getattr(self, "_update_thread", None) is not None:
            return
        thread = threading.Thread(target=self._watch_updates, name="vb-typer-updates", daemon=True)
        self._update_thread = thread
        thread.start()

    def _watch_updates(self) -> None:
        while not self.done.is_set():
            self.check_update()
            self.done.wait(updates.CHECK_INTERVAL_S)

    def check_update(self, announce: bool = False) -> None:
        """Consulta a versão publicada; avisa uma vez por versão nova."""
        info = updates.check(self.api)
        self.update_info = info
        if info is None:
            if announce:
                self._notify_fn("VB Typer", "Você já está na última versão.", "normal")
            return
        if info.version != self._update_notified:
            self._update_notified = info.version
            # Aviso de versão nova fura o filtro do indicador de propósito: é um
            # evento raro e o usuário precisa saber que há o que atualizar.
            self._notify_fn(
                "VB Typer — atualização",
                f"A versão {info.version} está disponível. Na bandeja: "
                f"Atualizar para {info.version}…",
                "normal",
            )
        elif announce:
            self._notify_fn(
                "VB Typer — atualização",
                f"A versão {info.version} está disponível.",
                "normal",
            )

    def apply_update(self) -> None:
        """Baixa, confere o checksum e troca o AppImage; depois reinicia."""
        info = self.update_info or updates.check(self.api)
        self.update_info = info
        if info is None:
            self._notify_fn("VB Typer", "Você já está na última versão.", "normal")
            return
        self._notify_fn("VB Typer — atualização", f"Baixando a versão {info.version}…", "normal")
        try:
            updater.apply(info, self.api)
        except updater.UpdateError as exc:
            self._notify("VB Typer — atualização", str(exc), "critical")
            return
        self.restart_requested = True
        self._notify_fn(
            "VB Typer — atualização",
            f"Versão {info.version} instalada. Reiniciando…",
            "normal",
        )
        time.sleep(0.8)
        self.done.set()

    def _watch_options(self) -> None:
        while not self.done.is_set():
            self.reload_preferences()
            self.refresh_options()
            self.done.wait(SETTINGS_POLL_S)

    def reload_preferences(self) -> bool:
        """Relê o ``desktop.json`` quando o arquivo muda; nada a fazer se não mudou.

        O carimbo do arquivo evita ler (e reaplicar) a cada volta: quem inicia o
        daemon com preferências já carregadas não é sobrescrito sem motivo.
        """
        stamp = self._preferences_stamp()
        if stamp is None or stamp == self._prefs_stamp:
            return False
        self._prefs_stamp = stamp
        current = preferences.load()
        if current == self.preferences:
            return False
        self.preferences = current
        self._apply_typing()
        return True

    @staticmethod
    def _preferences_stamp() -> int | None:
        try:
            return preferences.preference_file().stat().st_mtime_ns
        except OSError:
            return None

    def refresh_options(self) -> bool:
        """Sincroniza o que está escolhido no servidor com a bandeja e o ditado.

        Consulta ``/settings`` e compara a **versão** com a última aplicada: só
        busca a lista de perfis e reaplica as escolhas quando algo mudou (inclusive
        de outro aparelho). Uma falha da API mantém o que já estava em uso — a
        lista de perfis inclusive, para o menu não esvaziar enquanto o servidor
        volta. Devolve se houve mudança aplicada.
        """
        payload = self.api.settings_or_empty()
        if not payload:
            return False
        version = self._settings_fingerprint(payload)
        if version == self.settings_version:
            self._settings_ready = True
            return False
        self.settings_version = version
        profiles = self.api.list_profiles()
        self._apply_settings(payload, profiles)
        return True

    @staticmethod
    def _settings_fingerprint(payload: dict) -> str:
        """Versão publicada pela API; servidor antigo cai no conteúdo inteiro."""
        version = str(payload.get("version") or "")
        if version:
            return version
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)

    def _apply_settings(self, payload: dict, profiles: list[dict] | None = None) -> None:
        """Adota modelo, idioma, modo, perfil, listas e atalhos do servidor."""
        self._settings_ready = True
        model = str(payload.get("model") or "")
        language = str(payload.get("language") or "")
        mode = str(payload.get("mode") or "")
        profile = str(payload.get("default_profile") or "")
        smart_model = str(payload.get("smart_model") or "")
        if model:
            self.model = model
        if language:
            self.language = language
        if mode:
            self.mode_current = mode
        if smart_model:
            self.smart_model = smart_model
        models = payload.get("allowed_models")
        if isinstance(models, list) and models:
            self.models = [str(item) for item in models if item]
        smart_models = payload.get("allowed_smart_models")
        if isinstance(smart_models, list) and smart_models:
            self.smart_models = [str(item) for item in smart_models if item]
        if profiles:
            self.profiles = profiles
            slugs = {item["slug"] for item in profiles}
            if self.profile_override and self.profile_override not in slugs:
                # Perfil apagado na interface: a troca temporária perde o sentido.
                self.profile_override = ""
            if profile and profile not in slugs:
                # Perfil apagado na interface enquanto o cliente rodava.
                profile = "literal" if "literal" in slugs else ""
        if profile:
            self.profile_current = profile
        hotkeys = payload.get("hotkeys")
        if isinstance(hotkeys, dict) and hotkeys:
            self._apply_hotkeys({str(key): str(value) for key, value in hotkeys.items()})

    def _patch_setting(self, changes: dict) -> dict | None:
        """Grava uma escolha no servidor e já a adota aqui (sem esperar o laço)."""
        try:
            payload = self.api.patch_settings(changes)
        except ApiError as exc:
            self._notify("VB Typer — erro", str(exc), "critical")
            return None
        self.settings_version = self._settings_fingerprint(payload)
        self._apply_settings(payload)
        return payload

    def set_mode(self, value: str) -> bool:
        """Troca o modo de transcrição no backend (é ele que guarda a escolha)."""
        if value not in MODES:
            return False
        payload = self._patch_setting({"mode": value})
        if payload is None:
            return False
        self.mode_current = str(payload.get("mode") or value)
        # Cliente antigo trocando modo: o perfil acompanha (smart = revisado).
        default_profile = str(payload.get("default_profile") or "")
        if default_profile:
            self.profile_current = default_profile
        return True

    def set_model(self, value: str) -> bool:
        """Modelo de transcrição do servidor — vale para qualquer cliente."""
        if not value or (self.models and value not in self.models):
            return False
        return self._patch_setting({"model": value}) is not None

    def set_smart_model(self, value: str) -> bool:
        """Modelo da segunda chamada (revisão) — vale para qualquer cliente."""
        if not value or (self.smart_models and value not in self.smart_models):
            return False
        return self._patch_setting({"smart_model": value}) is not None

    def set_language(self, value: str) -> bool:
        """Idioma do reconhecimento; mesma regra do backend (2 a 16 letras)."""
        normalized = (value or "").strip().lower()
        if not 2 <= len(normalized) <= 16:
            return False
        return self._patch_setting({"language": normalized}) is not None

    def set_profile(self, slug: str) -> bool:
        """Troca o perfil de texto no backend (é ele que guarda a escolha)."""
        slugs = {item["slug"] for item in self.profiles}
        if not slug or (slugs and slug not in slugs):
            return False
        payload = self._patch_setting({"default_profile": slug})
        if payload is None:
            return False
        self.profile_current = str(payload.get("default_profile") or slug)
        # Escolha explícita (bandeja): o ciclo temporário perde a razão de ser.
        self.profile_override = ""
        mode = str(payload.get("mode") or "")
        if mode:
            self.mode_current = mode
        return True

    # -------------------------------------------------------- atalhos de perfil

    def profile_name(self, slug: str) -> str:
        for item in self.profiles:
            if item.get("slug") == slug:
                return str(item.get("name") or slug)
        return slug

    def cycle_profile(self, step: int = 1) -> bool:
        """Passa para o próximo perfil sem mexer no padrão gravado no backend."""
        if not step:
            return False
        with self.lock:
            if self.recorder is not None or self.busy:
                return False
            slugs = [str(item.get("slug") or "") for item in self.profiles]
            slugs = [slug for slug in slugs if slug]
            if not slugs:
                return False
            base = self.profile_override or self.profile_current or slugs[0]
            self.profile_override = next_profile(slugs, base, step)
            position = slugs.index(self.profile_override) + 1
            name = self.profile_name(self.profile_override)
            self._flash("profile", name, PROFILE_FLASH_S, detail=f"{position}/{len(slugs)}")
        return True

    def reset_profile(self) -> bool:
        """Volta ao perfil padrão configurado, descartando o ciclo."""
        with self.lock:
            if self.recorder is not None or self.busy:
                return False
            name = self.profile_name(self.profile_current) if self.profile_current else "padrão"
            self.profile_override = ""
            self._flash("profile", name, PROFILE_FLASH_S, detail="padrão")
        return True

    def on_combo(self, action: str) -> None:
        """Chamado pelo observador de combinações, na thread dele."""
        if action == PROFILE_DEFAULT:
            self.reset_profile()
        else:
            self.cycle_profile(STEPS.get(action, 0))

    def _apply_hotkeys(self, hotkeys: dict[str, str]) -> None:
        """Adota as combinações da interface; se mudaram, re-arma o grab."""
        if bindings(hotkeys) == bindings(self.hotkeys):
            return
        self.hotkeys = dict(hotkeys)
        self._restart_combo_watcher()

    def _start_combo_watcher(self) -> None:
        factory = getattr(self.platform, "combo_watcher", None)
        parsed = bindings(self.hotkeys)
        if factory is None or not parsed:
            return
        try:
            watcher = factory(parsed, self.on_combo, self._combo_failed)
        except Exception as exc:  # plataforma sem a capacidade, por exemplo
            self._combo_failed(str(exc))
            return
        self.combo_watcher = watcher
        watcher.start()

    def _restart_combo_watcher(self) -> None:
        watcher = self.combo_watcher
        self.combo_watcher = None
        # Parar fora do lock: o callback do observador toma o mesmo lock.
        if watcher is not None:
            watcher.stop()
        if self.listening:
            self._start_combo_watcher()

    def _combo_failed(self, message: str) -> None:
        """Avisa uma vez: um atalho ocupado não pode virar enxurrada de erros."""
        if self._combo_warned == message:
            return
        self._combo_warned = message
        self._notify(
            "VB Typer — atalhos",
            f"Troca de perfil por atalho indisponível: {message}.",
            "critical",
        )

    def stop_listener(self) -> None:
        """Pausa o ditado: cancela o trabalho em curso e descarta o áudio local."""
        self.cancel.set()
        worker = None
        with self.lock:
            self.paused = True
            self._cancel_timer()
            watcher = self.watcher
            self.watcher = None
            combos = self.combo_watcher
            self.combo_watcher = None
            recorder = self.recorder
            if recorder is not None:
                self.recorder = None
                self.busy = True
                worker = threading.Thread(
                    target=self._discard_capture, args=(recorder,), daemon=True
                )
                # Guardado em `self.worker` para o encerramento esperar a captura terminar.
                self.worker = worker
        # Nunca parar os observadores sob o lock: os callbacks deles tomam o mesmo lock.
        if watcher is not None:
            watcher.stop()
        if combos is not None:
            combos.stop()
        if worker is not None:
            worker.start()
        self._notify("VB Typer", "Ditado pausado; trabalho cancelado.")

    def toggle_listener(self) -> None:
        if self.listening:
            self.stop_listener()
            return
        self.start_listener()

    # --------------------------------------------------------------- gravação

    def start_recording(self) -> None:
        with self.lock:
            if self.paused or self.busy or self.recorder is not None:
                return
            self.cancel.clear()
            target = self.platform.active_window()
            if target is None:
                self._notify(
                    "VB Typer", "Não consegui identificar a janela de destino X11.", "critical"
                )
                return
            recorder = Recorder()
            try:
                recorder.start()
            except AudioError as exc:
                recorder.discard()
                self._notify("VB Typer", str(exc), "critical")
                return
            self.recorder = recorder
            self.target_window = target
            self.capture_timer = threading.Timer(MAX_AUDIO_SECONDS, self.stop_recording)
            self.capture_timer.daemon = True
            self.capture_timer.start()
        self._notify("VB Typer", "Gravando. Solte Ctrl ou Super para transcrever.")

    def stop_recording(self) -> None:
        """Solta do atalho ou limite de tempo: entrega o áudio para transcrição."""
        with self.lock:
            recorder = self.recorder
            if recorder is None:
                return
            self.recorder = None
            self.busy = True
            self._cancel_timer()
            target = self.target_window
            self.worker = threading.Thread(
                target=self._finish_and_transcribe, args=(recorder, target), daemon=True
            )
        self.worker.start()

    def _discard_capture(self, recorder: Recorder) -> None:
        try:
            recorder.stop()
        finally:
            recorder.discard()
            with self.lock:
                self.busy = False

    def _finish_and_transcribe(self, recorder: Recorder, target: int | None) -> None:
        path = recorder.path
        prepared = None
        try:
            interrupted = recorder.stop()
            if self.cancel.is_set():
                return
            repaired = False
            if interrupted:
                repaired = repair_interrupted_wav_header(path)
            returncode = recorder.returncode
            if returncode not in (0, -signal.SIGINT, 130) and not (
                returncode == 1 and interrupted and repaired
            ):
                detail = recorder.last_stderr()
                suffix = f" {detail}" if detail else ""
                raise AudioError(f"Gravador de áudio falhou (código {returncode}).{suffix}")
            duration = validate_wav(path, recorder.elapsed)
            if self.cancel.is_set():
                return
            self._notify("VB Typer", "Áudio gravado. Transcrevendo…")
            # O PCM ocupa ~8× o mesmo áudio em Opus: fora da máquina local o
            # upload menor chega antes. A conversão nunca derruba o ditado.
            upload, content_type = path, "audio/wav"
            if compress.should_compress(self.preferences.upload_format, self.api.base_url):
                converted = compress.to_opus(path)
                if converted is not None:
                    prepared, upload, content_type = converted, converted, "audio/ogg"
            job = self._wait_for_terminal(self._submit(upload, content_type, duration))
            if job is None:
                return
            self._insert(job, target)
        except Cancelled:
            pass
        except Exception as exc:
            if not self.cancel.is_set():
                self._notify("VB Typer — erro", str(exc), "critical")
        finally:
            path.unlink(missing_ok=True)
            if prepared is not None:
                prepared.unlink(missing_ok=True)
            with self.lock:
                self.busy = False
                self.job_phase = ""

    # ------------------------------------------------------------ transcrição

    def _options(self) -> tuple[str | None, str, str]:
        """Modelo, idioma e perfil vigentes; a falha não impede o ditado.

        Sai do que o ``refresh_options`` já leu (a cada 10 s) em vez de pedir as
        configurações de novo a cada ditado: era uma ida e volta inteira antes
        do upload, só para repetir o que a bandeja já sabia. A leitura síncrona
        só acontece na primeira vez, quando ainda não há nada em cache.
        """
        if not self._settings_ready:
            self.refresh_options()
        model = self.preferences.stt_model or self.model
        return (
            model or None,
            self.language or "pt",
            self.profile_override or self.profile_current or "",
        )

    def _submit(self, path, content_type: str, duration_s: float | None = None) -> Job:
        model, language, profile = self._options()
        self.job_phase = ""
        if model and model == self._model_rejected:
            # O servidor já recusou este modelo: não insistir a cada ditado.
            model = None
        try:
            return self.api.create_job(
                path.read_bytes(),
                filename=path.name,
                content_type=content_type,
                model=model,
                language=language,
                profile=profile or None,
                duration_s=duration_s,
            )
        except ApiError as exc:
            if not model or exc.code != "invalid_model":
                raise
            # Modelo pedido pelo cliente fora da lista do servidor: o ditado
            # continua com o padrão dele, em vez de virar erro na tela.
            self._model_rejected = model
            return self.api.create_job(
                path.read_bytes(),
                filename=path.name,
                content_type=content_type,
                language=language,
                profile=profile or None,
                duration_s=duration_s,
            )

    def _wait_for_terminal(self, job: Job) -> Job | None:
        """Acompanha o job consultando na hora e espaçando só se ele demorar."""
        deadline = time.monotonic() + self.job_timeout
        self.job_phase = job.phase
        delay = 0.0
        while True:
            if self.cancel.is_set():
                self._request_cancel(job)
                return None
            if job.finished:
                return job
            if time.monotonic() >= deadline:
                self._request_cancel(job)
                raise RuntimeError("Tempo limite de transcrição excedido.")
            if delay > 0:
                self.cancel.wait(delay)
            # Primeira consulta imediata: o job curto pode já estar pronto.
            delay = self._next_poll_delay(delay)
            job = self.api.get_job(job.id)
            self.job_phase = job.phase

    def _next_poll_delay(self, current: float) -> float:
        """Intervalo seguinte: começa no mínimo e dobra até o teto."""
        if self.poll_interval <= 0:
            return 0.0
        if current <= 0:
            return self.poll_interval
        return min(max(self.poll_interval, current * 2), POLL_MAX_INTERVAL_S)

    def _request_cancel(self, job: Job) -> None:
        with contextlib.suppress(ApiError):
            self.api.cancel_job(job.id)

    def _insert(self, job: Job, target: int | None) -> None:
        if job.status != "succeeded":
            raise RuntimeError(job.error or "A transcrição falhou.")
        text = apply_guard((job.text or "").strip(), job.delivery)
        if not text:
            # Perfil contínuo com tudo já escrito: o job conclui sem texto e não há
            # nada a inserir. Isso é sucesso, não erro de reconhecimento.
            self._flash("nothing", "nada a acrescentar", NOTHING_FLASH_S)
            self._notify(
                "VB Typer", "Nada a acrescentar: o ditado repetia o que já estava escrito."
            )
            return
        self.last_transcript = text
        if self.cancel.is_set():
            return
        started = time.monotonic()
        self.platform.type_text(text, target, self.cancel)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        # O aviso não espera o histórico: o PATCH é informativo e leva uma ida
        # e volta que não pode atrasar o "inserido" na tela.
        self._flash("inserted", "inserido", INSERTED_FLASH_S)
        self._mark_inserted(job, elapsed_ms)
        self._notify("VB Typer", "Transcrição inserida no aplicativo que estava em foco.")

    def _mark_inserted(self, job: Job, insert_ms: int) -> None:
        """O histórico é informativo: uma falha aqui não invalida a inserção."""
        if job.transcription_id is None:
            return
        try:
            self.api.mark_inserted(job.transcription_id, True, insert_ms)
        except ApiError as exc:
            print(f"Falha ao registrar a inserção no histórico: {exc}", file=sys.stderr, flush=True)

    # -------------------------------------------------------------- ciclo de vida

    def control_command(self, command: str, value: str | None = None) -> dict:
        """Comandos da bandeja; nunca bloqueiam a thread do socket."""
        if command == "state":
            return self.state_snapshot()
        if command == "mode":
            return {"ok": self.set_mode(value or "")}
        if command == "profile":
            return {"ok": self.set_profile(value or "")}
        if command == "model":
            return {"ok": self.set_model(value or "")}
        if command == "smart_model":
            return {"ok": self.set_smart_model(value or "")}
        if command == "language":
            return {"ok": self.set_language(value or "")}
        if command == "update":
            threading.Thread(target=self.apply_update, daemon=True).start()
            return {"ok": True}
        if command == "check_update":
            threading.Thread(
                target=self.check_update, kwargs={"announce": True}, daemon=True
            ).start()
            return {"ok": True}
        actions = {
            "show": self.show_ui,
            "toggle": self.toggle_listener,
            "configure": self.configure,
            "quit": self.shutdown,
        }
        action = actions.get(command)
        if action is None:
            return {"ok": False}
        threading.Thread(target=action, daemon=True).start()
        return {"ok": True}

    def configure(self) -> bool:
        """Troca URL/token com o diálogo, sem reiniciar o cliente.

        O diálogo é bloqueante e roda numa thread do socket de controle; o
        cliente da API só é substituído depois de salvar, e nunca no meio de
        uma gravação ou transcrição.
        """
        if self.busy or self.recorder is not None:
            self._notify_fn(
                "VB Typer", "Aguarde a transcrição atual terminar para trocar a conexão."
            )
            return False
        try:
            result = connection.configure_interactively(self.api.base_url, self.preferences)
        except (OSError, ValueError) as exc:
            self._notify_fn(
                "VB Typer — erro", f"Não foi possível salvar a conexão: {exc}", "critical"
            )
            return False
        if result is None:
            return False
        self.api.close()
        self.api = ApiClient(base_url=result.url)
        self.preferences = preferences.load()
        self._prefs_stamp = self._preferences_stamp()
        self._apply_typing()
        self._notify_fn("VB Typer", "Conexão atualizada.", "normal")
        return True

    def show_ui(self) -> bool:
        try:
            return bool(self._open_ui_fn())
        except Exception:
            return False

    def wait(self) -> None:
        """Bloqueia até o encerramento ser pedido (ou até Ctrl+C)."""
        self.done.wait()

    def shutdown(self) -> None:
        self.quitting = True
        if self.listening or self.recorder is not None:
            self.stop_listener()
        else:
            self.cancel.set()
            with self.lock:
                self.paused = True
        worker = self.worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=5)
        self.done.set()
