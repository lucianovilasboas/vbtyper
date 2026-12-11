// Cliente da API v1. O navegador roda na mesma origem do backend, então o
// cookie HttpOnly acompanha as requisições automaticamente — o token nunca
// passa pelo JavaScript.

const BASE = "/api/v1";

// Respostas de erro nem sempre são JSON do backend: um proxy ou um servidor
// estático pode devolver uma página HTML (502/503). Esse HTML nunca deve virar
// mensagem de interface — o campo de status mostraria as próprias tags.
const MAX_TEXT_ERROR = 200;

// Identidade deste navegador. Fica no localStorage porque cada perfil de
// navegador é um aparelho diferente — é assim que a central separa o uso.
const DEVICE_KEY = "vbtyper.device";

function platformName() {
  const ua = navigator.userAgent || "";
  if (/Android/i.test(ua)) return "android";
  if (/iPhone|iPad|iPod/i.test(ua)) return "ios";
  if (/Windows/i.test(ua)) return "windows";
  if (/Mac OS X|Macintosh/i.test(ua)) return "macos";
  if (/Linux/i.test(ua)) return "linux";
  return "web";
}

function browserName() {
  const ua = navigator.userAgent || "";
  const browser = /Firefox\//.test(ua)
    ? "Firefox"
    : /Edg\//.test(ua)
      ? "Edge"
      : /Chrome\//.test(ua)
        ? "Chrome"
        : /Safari\//.test(ua)
          ? "Safari"
          : "Navegador";
  // Cabeçalho HTTP é ASCII: nada de "·" nem acentos aqui.
  return `${browser} ${platformName()}`;
}

export function deviceIdentity() {
  let saved = null;
  try {
    saved = JSON.parse(localStorage.getItem(DEVICE_KEY) || "null");
  } catch {
    saved = null;
  }
  if (!saved || !saved.id) {
    saved = { id: crypto.randomUUID(), name: browserName(), platform: platformName() };
    try {
      localStorage.setItem(DEVICE_KEY, JSON.stringify(saved));
    } catch {
      // Sem localStorage (modo privado): a origem vale só nesta sessão.
    }
  }
  return saved;
}

function deviceHeaders() {
  const identity = deviceIdentity();
  return {
    "X-Device-Id": identity.id,
    "X-Device-Name": identity.name,
    "X-Device-Platform": identity.platform,
  };
}

function errorMessage(payload, status) {
  const detail = payload && typeof payload === "object" ? payload.error?.message : undefined;
  if (detail) return detail;
  if (typeof payload === "string") {
    const text = payload.trim();
    if (text && text.length <= MAX_TEXT_ERROR && !/<[a-z!/]/i.test(text)) return text;
  }
  return `Erro HTTP ${status}`;
}

async function request(path, { method = "GET", body, headers = {} } = {}) {
  const options = {
    method,
    credentials: "same-origin",
    headers: { ...deviceHeaders(), ...headers },
  };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`${BASE}${path}`, options);
  } catch {
    throw new Error("Não foi possível falar com o backend. Ele está no ar?");
  }

  if (response.status === 204) return null;

  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const error = new Error(errorMessage(payload, response.status));
    error.code = payload && payload.error ? payload.error.code : undefined;
    error.status = response.status;
    throw error;
  }
  return payload;
}

function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, value);
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  info: () => request("/info"),
  ready: () => request("/ready"),
  getSettings: () => request("/settings"),
  patchSettings: (changes) => request("/settings", { method: "PATCH", body: changes }),
  testConnection: () => request("/settings/test", { method: "POST" }),

  listProfiles: () => request("/profiles"),
  createProfile: (body) => request("/profiles", { method: "POST", body }),
  patchProfile: (slug, body) =>
    request(`/profiles/${encodeURIComponent(slug)}`, { method: "PATCH", body }),
  deleteProfile: (slug) =>
    request(`/profiles/${encodeURIComponent(slug)}`, { method: "DELETE" }),
  renderTranscription: (id, profile) =>
    request(`/transcriptions/${id}/render`, { method: "POST", body: { profile } }),

  createJob(file, { model, language, mode, profile, duration } = {}) {
    const form = new FormData();
    form.append("file", file, file.name || "gravacao.webm");
    if (model) form.append("model", model);
    if (language) form.append("language", language);
    if (mode) form.append("mode", mode);
    if (profile) form.append("profile", profile);
    // WebM/OGG não trazem a duração no cabeçalho: quem sabe é o cronômetro do
    // navegador. O backend só usa isto quando não consegue ler do arquivo.
    if (Number.isFinite(duration) && duration > 0) {
      form.append("duration_s", duration.toFixed(3));
    }
    return request("/transcription-jobs", { method: "POST", body: form });
  },
  getJob: (id) => request(`/transcription-jobs/${id}`),
  cancelJob: (id) => request(`/transcription-jobs/${id}`, { method: "DELETE" }),

  listTranscriptions: (params = {}) => request(`/transcriptions${query(params)}`),
  getTranscription: (id) => request(`/transcriptions/${id}`),
  patchTranscription: (id, changes) =>
    request(`/transcriptions/${id}`, { method: "PATCH", body: changes }),
  deleteTranscription: (id) => request(`/transcriptions/${id}`, { method: "DELETE" }),

  stats: (params = {}) => request(`/stats${query(params)}`),

  latestRelease: () => request("/releases/latest"),

  listDevices: () => request("/devices"),
  renameDevice: (id, name) =>
    request(`/devices/${encodeURIComponent(id)}`, { method: "PATCH", body: { name } }),
  forgetDevice: (id) => request(`/devices/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
