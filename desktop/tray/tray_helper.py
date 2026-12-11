"""Bandeja do sistema para o VB Typer (processo auxiliar GTK3).

Roda com o Python do sistema (/usr/bin/python3), que tem PyGObject e
AyatanaAppIndicator3. Conversa com o app por um socket Unix local.

Cores do ícone:
  * ditado desativado -> vermelho
  * ditado ativo      -> verde
  * gravando          -> pisca (verde/claro) e volta à cor anterior ao soltar
"""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

POLL_MS = 400
BUSY_BLINK_MS = 180
ICON_FALLBACK = "audio-input-microphone"

# O item do AppIndicator vive no watcher do painel. No login, o cliente pode
# subir antes do host da bandeja terminar de se estabelecer: o registro some e
# o ícone fica invisível para sempre (o processo continua vivo). Por isso o
# helper confere se o item está lá e recria o indicador quando não está.
ITEM_ID = "vb-typer"
WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
WATCHER_INTERFACE = WATCHER_NAME
REGISTRATION_CHECKS_MS = (2000, 4000, 8000, 16000, 32000)
REGISTRATION_STEADY_MS = 60000


def item_path(name: str = ITEM_ID) -> str:
    """Caminho do item no barramento: `vb-typer` -> .../vb_typer."""
    return "/org/ayatana/NotificationItem/" + name.replace("-", "_")


def is_registered(items, name: str = ITEM_ID) -> bool:
    """A lista do watcher contém o nosso item? (entradas são ``:1.x/<caminho>``)"""
    wanted = item_path(name)
    return any(str(entry).endswith(wanted) for entry in items or ())


def icon_name(dictating: bool, recording: bool, blink: bool = False,
              processing: bool = False, busy_alt: bool = False) -> str:
    """Verde = ditado ativo, vermelho = desativado, pisca gravando,
    laranja piscando (mais rápido) enquanto transcreve."""
    if processing:
        return "tray_busy_alt" if busy_alt else "tray_busy"
    if recording:
        return "tray_rec" if blink else "tray_on"
    return "tray_on" if dictating else "tray_off"


PROFILE_MARK = " ✓"


def profile_label(name: str, active: bool) -> str:
    """Rótulo de um perfil: o vigente é marcado no próprio texto."""
    return f"{name}{PROFILE_MARK}" if active else name


# Idiomas oferecidos na bandeja: os mesmos que a interface web lista. O código
# atual fora desta lista continua selecionável (aparece pelo próprio código).
LANGUAGE_CHOICES = (
    ("pt", "Português"),
    ("en", "English"),
    ("es", "Español"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("it", "Italiano"),
    ("ja", "日本語"),
    ("zh", "中文"),
)
LANGUAGE_NAMES = dict(LANGUAGE_CHOICES)


def language_label(code: str) -> str:
    """Nome legível do idioma; código desconhecido aparece como veio."""
    name = LANGUAGE_NAMES.get(code)
    return f"{name} ({code})" if name else code


def choice_signature(values) -> tuple[str, ...]:
    """Lista de escolhas na ordem exibida — a chave de "a lista mudou"."""
    return tuple(str(value) for value in values or () if value)


def choice_label(name: str, active: bool) -> str:
    """Rótulo de uma escolha: a vigente é marcada no próprio texto."""
    return f"{name}{PROFILE_MARK}" if active else name


def profile_signature(profiles) -> tuple[tuple[str, str], ...]:
    """Pares ``(slug, nome)`` na ordem exibida — a chave de "a lista mudou"."""
    signature = []
    for item in profiles or ():
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip()
        if not slug:
            continue
        signature.append((slug, str(item.get("name") or slug)))
    return tuple(signature)


class ChoiceMenu:
    """Submenu de escolhas do servidor (modelo, revisão, idioma).

    Mesmo padrão dos perfis: itens simples, com a escolha vigente marcada no
    próprio rótulo — ``RadioMenuItem``/``CheckMenuItem`` foram descartados porque
    o host do AppIndicator ativava um item sozinho no primeiro uso. O submenu é
    reconstruído só quando a lista muda, e some quando ela vem vazia (API fora).
    """

    def __init__(self, gtk, menu, title: str, command: str, send, label_for=None) -> None:
        self.Gtk = gtk
        self.command = command
        self.send = send
        self.label_for = label_for or (lambda value: value)
        self.submenu = gtk.Menu()
        self.item = gtk.MenuItem(label=title)
        self.item.set_submenu(self.submenu)
        self.item.show()
        menu.append(self.item)
        self.items: dict[str, object] = {}
        self.signature: tuple[str, ...] | None = None
        self.current = ""

    def sync(self, values, current: str) -> None:
        """Acompanha a lista e marca a escolha vigente."""
        signature = choice_signature(values)
        if signature != self.signature:
            self.signature = signature
            for item in self.items.values():
                self.submenu.remove(item)
            self.items.clear()
            for value in signature:
                item = self.Gtk.MenuItem(label=self.label_for(value))
                item.connect("activate", lambda *_, v=value: self.send(self.command, v))
                item.show()
                self.submenu.append(item)
                self.items[value] = item
            self.current = ""  # a lista mudou: remarca a vigente
            if signature:
                self.item.show()
            else:
                self.item.hide()
        self._mark(current)

    def _mark(self, current: str) -> None:
        if current == self.current:
            return
        self.current = current
        for value in self.signature:
            item = self.items.get(value)
            if item is not None:
                item.set_label(choice_label(self.label_for(value), value == current))


class Tray:
    def __init__(self, socket_path: str, assets: Path) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import Gio, GLib, Gtk
        from gi.repository import AyatanaAppIndicator3 as AppIndicator

        self.GLib = GLib
        self.Gio = Gio
        self.Gtk = Gtk
        self.AppIndicator = AppIndicator
        self.socket_path = socket_path
        self.assets = assets
        self.last_state = ""
        self.blink = False
        self.processing = False
        self.busy_alt = False
        # Quantas vezes já tentamos registrar; controla o intervalo do vigia.
        self.registration_attempts = 0

        self.menu = self.Gtk.Menu()
        self.open_item = self.Gtk.MenuItem(label="Abrir configurações")
        self.open_item.connect("activate", lambda *_: self.send("show"))
        self.open_item.show()
        self.menu.append(self.open_item)

        self.toggle_item = self.Gtk.MenuItem(label="Iniciar ditado")
        self.toggle_item.connect("activate", lambda *_: self.send("toggle"))
        self.toggle_item.show()
        self.menu.append(self.toggle_item)

        # --- acrescentado no 2.0: perfis de texto na bandeja ---
        # Um único item "Perfis" abre o submenu, para o menu principal não crescer
        # com dez perfis. Itens simples, com o vigente marcado no próprio rótulo.
        # Itens de rádio foram descartados: o host do AppIndicator constrói o menu
        # no primeiro uso e ativava um item sozinho, trocando a escolha sem clique.
        self.menu.append(self.Gtk.SeparatorMenuItem())
        self.profile_menu = self.Gtk.Menu()
        self.profile_item = self.Gtk.MenuItem(label="Perfis")
        self.profile_item.set_submenu(self.profile_menu)
        self.profile_item.show()
        self.menu.append(self.profile_item)
        self.profile_items = {}
        self.shown_profiles = ()
        self.shown_profile = ""
        # -----------------------------------------------------

        # --- acrescentado no 2.0: modelo, revisão e idioma na bandeja ---
        # As escolhas vivem no servidor; aqui só se escolhe e se marca a vigente,
        # para a web e o cliente ficarem sempre iguais.
        self.model_menu = ChoiceMenu(
            Gtk, self.menu, "Modelo de transcrição", "model", self.send
        )
        self.smart_menu = ChoiceMenu(
            Gtk, self.menu, "Modelo de revisão", "smart_model", self.send
        )
        self.language_menu = ChoiceMenu(
            Gtk, self.menu, "Idioma", "language", self.send, label_for=language_label
        )
        # ----------------------------------------------------------------

        self.menu.append(self.Gtk.SeparatorMenuItem())
        configure_item = self.Gtk.MenuItem(label="Configurar conexão…")
        configure_item.connect("activate", lambda *_: self.send("configure"))
        configure_item.show()
        self.menu.append(configure_item)

        # --- acrescentado no 2.0: atualização do cliente (invariante 31) ---
        # Sempre visível: sem versão nova, checa na hora; com versão nova, baixa,
        # confere o checksum e reinicia. O rótulo é trocado pelo `refresh`.
        self.shown_update = ""
        self.update_item = self.Gtk.MenuItem(label="Verificar atualizações…")
        self.update_item.connect("activate", self._on_update)
        self.update_item.show()
        self.menu.append(self.update_item)
        # ------------------------------------------------------------------

        quit_item = self.Gtk.MenuItem(label="Sair")
        quit_item.connect("activate", lambda *_: self.send("quit"))
        quit_item.show()
        self.menu.append(quit_item)

        # O indicador só existe depois do menu: o vigia pode recriá-lo.
        self._make_indicator()

        # O primeiro estado já preenche o submenu; o host relê a árvore ao receber
        # o menu pronto, então a lista não depende do primeiro uso.
        self.refresh()
        self.GLib.timeout_add(POLL_MS, self.refresh)
        self.GLib.timeout_add(REGISTRATION_CHECKS_MS[0], self._check_registration)

    def _make_indicator(self) -> None:
        self.indicator = self.AppIndicator.Indicator.new(
            ITEM_ID, ICON_FALLBACK, self.AppIndicator.IndicatorCategory.APPLICATION_STATUS
        )
        self.indicator.set_status(self.AppIndicator.IndicatorStatus.ACTIVE)
        self.indicator.set_title("VB Typer")
        self.indicator.set_menu(self.menu)
        self.indicator.set_secondary_activate_target(self.open_item)

    def _registered_items(self) -> list[str] | None:
        """Itens no watcher do painel; ``None`` quando ele não responde."""
        try:
            bus = self.Gio.bus_get_sync(self.Gio.BusType.SESSION, None)
            result = bus.call_sync(
                WATCHER_NAME,
                WATCHER_PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                self.GLib.Variant("(ss)", (WATCHER_INTERFACE, "RegisteredStatusNotifierItems")),
                None,
                self.Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            return list(result.unpack()[0] or [])
        except Exception:  # noqa: BLE001 - watcher fora do ar: tenta de novo depois
            return None

    def _check_registration(self) -> bool:
        """Recria o indicador quando o login perde o registro do item.

        O processo pode subir antes do host da bandeja: o item some sem erro e
        o ícone nunca aparece. Recriar o indicador registra de novo. Depois de
        registrado, o vigia continua, devagar, para o caso de o watcher
        reiniciar (sessão gráfica reiniciada, por exemplo).
        """
        items = self._registered_items()
        registered = items is None or is_registered(items)
        if not registered:
            self._rebuild_indicator()
            delay = REGISTRATION_CHECKS_MS[
                min(self.registration_attempts, len(REGISTRATION_CHECKS_MS) - 1)
            ]
            self.registration_attempts += 1
        else:
            self.registration_attempts = 0
            delay = REGISTRATION_STEADY_MS
        self.GLib.timeout_add(delay, self._check_registration)
        return False

    def _rebuild_indicator(self) -> None:
        try:
            self.indicator.set_status(self.AppIndicator.IndicatorStatus.PASSIVE)
        except Exception:  # noqa: BLE001 - indicador antigo já pode ter sumido
            pass
        self._make_indicator()
        self.refresh()

    def _on_update(self, *_) -> None:
        self.send("update" if self.shown_update else "check_update")

    def icon_path(self, name: str) -> str:
        candidate = self.assets / f"{name}.png"
        return str(candidate) if candidate.exists() else ICON_FALLBACK

    def send(self, command: str, value: str | None = None) -> dict:
        try:
            payload = {"cmd": command}
            if value is not None:
                payload["value"] = value
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(1.5)
                client.connect(self.socket_path)
                client.sendall((json.dumps(payload) + "\n").encode())
                data = client.recv(65536)
            return json.loads(data.decode() or "{}")
        except (OSError, ValueError):
            return {}

    def _blink_busy(self) -> bool:
        if self.processing:
            self.busy_alt = not self.busy_alt
            icon = icon_name(True, False, processing=True, busy_alt=self.busy_alt)
            self.indicator.set_icon_full(self.icon_path(icon), "Transcrevendo…")
            self.last_state = f"processing:{icon}"
        return True

    def refresh(self) -> bool:
        state = self.send("state")
        if not state:
            # App encerrou: a bandeja não faz sentido sozinha.
            self.Gtk.main_quit()
            return False
        update_version = str((state.get("update") or {}).get("version") or "")
        if update_version != self.shown_update:
            self.shown_update = update_version
            self.update_item.set_label(
                f"Atualizar para {update_version}…"
                if update_version
                else "Verificar atualizações…"
            )
        dictating = bool(state.get("dictating"))
        recording = bool(state.get("recording"))
        processing = str(state.get("state")) == "processing"
        self.processing = processing
        if processing:
            icon = icon_name(dictating, False, processing=True, busy_alt=self.busy_alt)
            tooltip = "Transcrevendo…"
        elif recording:
            self.blink = not self.blink
            icon, tooltip = icon_name(dictating, True, self.blink), "Gravando…"
        elif dictating:
            icon, tooltip = icon_name(True, False), "Ditado ativo"
        else:
            icon, tooltip = icon_name(False, False), "Ditado desativado"
        marker = f"{state.get('state')}:{icon}"
        if marker != self.last_state:
            self.last_state = marker
            self.indicator.set_icon_full(self.icon_path(icon), tooltip)
            self.toggle_item.set_label("Parar ditado" if dictating else "Iniciar ditado")
        self._sync_profiles(state.get("profiles") or (), str(state.get("profile") or ""))
        self.model_menu.sync(state.get("models") or (), str(state.get("model") or ""))
        self.smart_menu.sync(state.get("smart_models") or (), str(state.get("smart_model") or ""))
        languages = [code for code, _ in LANGUAGE_CHOICES]
        current_language = str(state.get("language") or "")
        if current_language and current_language not in languages:
            # Idioma posto na interface fora da lista curta continua selecionável.
            languages.insert(0, current_language)
        self.language_menu.sync(languages, current_language)
        return True

    def _sync_profiles(self, profiles, current: str) -> None:
        """Acompanha a lista de perfis, que muda quando alguém edita na interface."""
        signature = profile_signature(profiles)
        if signature != self.shown_profiles:
            self.shown_profiles = signature
            for item in self.profile_items.values():
                self.profile_menu.remove(item)
            self.profile_items.clear()
            for slug, name in signature:
                item = self.Gtk.MenuItem(label=name)
                item.connect("activate", lambda *_, s=slug: self.send("profile", s))
                item.show()
                self.profile_menu.append(item)
                self.profile_items[slug] = item
            self.shown_profile = ""  # a lista mudou: remarca o vigente
            # Sem perfis (API fora do ar) o item some, em vez de abrir vazio.
            if signature:
                self.profile_item.show()
            else:
                self.profile_item.hide()
        self._sync_profile(current)

    def _sync_profile(self, current: str) -> None:
        """Marca no menu o perfil vigente (pode ter sido trocado na interface)."""
        if current == self.shown_profile:
            return
        self.shown_profile = current
        for slug, name in self.shown_profiles:
            item = self.profile_items.get(slug)
            if item is not None:
                item.set_label(profile_label(name, slug == current))


def main() -> int:
    if len(sys.argv) < 2:
        print("uso: tray_helper.py <socket> [pasta de ícones]", file=sys.stderr)
        return 2
    assets = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent / "assets"
    tray = Tray(sys.argv[1], assets)
    tray.Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
