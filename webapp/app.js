"use strict";

const tg = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData !== undefined ? window.Telegram.WebApp : null;
const inTelegram = !!(tg && tg.initData);

const CHIP_NAMES = {
  none: "Без чипа",
  wildcard: "Wildcard",
  limitless: "Limitless",
  "extra-drs": "Extra DRS",
  "no-negative": "No Negative",
  autopilot: "Autopilot",
};
const TAGS = {
  "темп+": ["Темп выше", "t-pace-up"],
  "темп-": ["Проблемы с темпом", "t-pace-down"],
  "штраф": ["Штраф", "t-alert"],
  "замена/здоровье": ["Замена или здоровье", "t-alert"],
  "авария/поломка": ["Авария или поломка", ""],
  "обновления": ["Обновления", ""],
};

const state = {
  data: null,
  result: null,
  byId: {},
  settings: { team: [], bank: "", freeTransfers: null, chip: "none", lock: [], exclude: [] },
  kind: "driver",
  sort: "expected",
  fp: 0,
  open: null,
  profile: "optimal",
};

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 1) => (n == null ? "—" : Number(n).toFixed(d));
const signed = (n) => (Math.abs(n) < 0.05 ? "0" : (n > 0 ? "+" : "−") + Math.abs(n).toFixed(1));
function plural(n, one, few, many) {
  const a = Math.abs(Math.round(n)) % 100, b = a % 10;
  if (a > 10 && a < 20) return many;
  if (b === 1) return one;
  if (b >= 2 && b <= 4) return few;
  return many;
}
const pts = (n) => plural(n, "очко", "очка", "очков");

/* ------------------------------------------------------------ хранилище настроек */
const store = {
  key: "pitwall.settings.v1",
  load() {
    return new Promise((resolve) => {
      let done = false;
      const finish = (v) => { if (!done) { done = true; resolve(v); } };
      const fromLocal = () => {
        try { finish(JSON.parse(localStorage.getItem(this.key) || "null")); } catch { finish(null); }
      };
      if (tg && tg.CloudStorage && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9")) {
        // Некоторые мобильные клиенты Telegram не вызывают колбэк — не ждём дольше 1.5 с
        setTimeout(fromLocal, 1500);
        try {
          tg.CloudStorage.getItem(this.key, (err, val) => {
            if (err || !val) return fromLocal();
            try { finish(JSON.parse(val)); } catch { fromLocal(); }
          });
        } catch { fromLocal(); }
      } else fromLocal();
    });
  },
  save(obj) {
    const s = JSON.stringify(obj);
    try { localStorage.setItem(this.key, s); } catch { /* приватный режим */ }
    if (tg && tg.CloudStorage && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9")) {
      try { tg.CloudStorage.setItem(this.key, s); } catch { /* нет доступа */ }
    }
  },
};

/* ------------------------------------------------------------ API */
async function api(path, body) {
  const headers = { "Content-Type": "application/json" };
  if (tg && tg.initData) headers["X-Telegram-Init-Data"] = tg.initData;
  const res = await fetch(path, body ? { method: "POST", headers, body: JSON.stringify(body) } : { headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Сервер ответил ${res.status}`);
  return data;
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), 2600);
}
const haptic = (type = "selection") => {
  try {
    if (!tg || !tg.HapticFeedback) return;
    type === "selection" ? tg.HapticFeedback.selectionChanged() : tg.HapticFeedback.notificationOccurred(type);
  } catch { /* старый клиент */ }
};

/* ------------------------------------------------------------ тема */
function applyTheme() {
  const scheme = tg && tg.colorScheme ? tg.colorScheme : null;
  if (scheme) document.documentElement.dataset.theme = scheme;
  try {
    tg && tg.setHeaderColor && tg.setHeaderColor("#161b21");
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
    tg && tg.setBackgroundColor && tg.setBackgroundColor(bg);
    tg && tg.setBottomBarColor && tg.setBottomBarColor(getComputedStyle(document.documentElement).getPropertyValue("--surface").trim());
  } catch { /* старый клиент */ }
}

/* ------------------------------------------------------------ шапка и отсчёт */
function renderHero() {
  const g = state.data.gameday;
  $("#gp-name").textContent = g.name;
  const bits = [g.circuit, g.sprint ? "спринт-уик-энд" : null, `этап ${g.id}`].filter(Boolean);
  $("#gp-sub").textContent = bits.join(", ");
  tick();
  clearInterval(renderHero._i);
  renderHero._i = setInterval(tick, 1000);
}
function tick() {
  const g = state.data.gameday;
  if (!g.deadline) return;
  const end = new Date(g.deadline).getTime();
  const left = end - Date.now();
  const clock = $("#clock");
  if (left <= 0 || g.locked) {
    $("#clock-digits").textContent = "закрыто";
    $("#clock-label").textContent = "составы заблокированы";
    $("#kerb-fill").style.width = "100%";
    return;
  }
  const s = Math.floor(left / 1000);
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const pad = (x) => String(x).padStart(2, "0");
  $("#clock-digits").textContent = d > 0 ? `${d} д ${pad(h)}:${pad(m)}` : `${pad(h)}:${pad(m)}:${pad(sec)}`;
  $("#clock-label").textContent = "до дедлайна";
  clock.classList.toggle("is-urgent", left < 3 * 3600 * 1000);
  const week = 7 * 86400 * 1000;
  $("#kerb-fill").style.width = `${Math.max(2, Math.min(100, (1 - left / week) * 100))}%`;
}

/* ------------------------------------------------------------ вкладка «Состав» */
function rowHtml(p, pos, boost) {
  const badge = boost > 1 ? `<span class="drs ${boost === 3 ? "x3" : ""}">DRS ×${boost}</span>` : "";
  const sub = p.kind === "driver" ? `${esc(p.name)}, ${esc(p.team)}` : `${p.selected}% менеджеров`;
  return `<div class="row" style="--team:${p.color}">
    <span class="row-pos">${pos}</span><span class="row-strip"></span>
    <div class="row-main"><div class="row-code">${esc(p.kind === "driver" ? p.code : p.name)}${badge}</div><div class="row-name">${sub}</div></div>
    <span class="row-price">${fmt(p.price)}</span>
    <span class="row-exp ${p.best ? "is-best" : ""}">${fmt(p.expected * (boost || 1))}</span>
  </div>`;
}

function renderLineup() {
  const r = state.result;
  const tower = $("#tower");
  if (!r) return;
  const profiles = r.profiles || [];
  const prof = profiles.find((p) => p.key === state.profile) || profiles[0] || null;
  $("#profiles").innerHTML = profiles.map((p) =>
    `<button type="button" role="radio" data-profile="${p.key}" aria-checked="${prof && p.key === prof.key}">${esc(p.name)}</button>`).join("");
  $("#profile-desc").textContent = prof ? prof.desc : "";
  if (!r.lineups.length) {
    $("#summary").innerHTML = "";
    tower.innerHTML = `<p class="empty">Под эти условия состав не собирается. Проверьте бюджет и игроков с пометками «всегда брать» и «не брать».</p>`;
    $("#transfers").innerHTML = $("#alternatives").innerHTML = "";
    return;
  }
  const lu = prof ? prof.lineup : r.lineups[0];
  const isBest = !prof || prof.key === "optimal";
  const unlimited = r.chip === "limitless";
  const left = r.budget - lu.cost;
  const note = [];
  if (r.chip !== "none") note.push(`Чип: ${CHIP_NAMES[r.chip]}.`);
  if (r.current) note.push(`Трансферов ${lu.transfers}, штраф ${lu.penalty ? "−" + lu.penalty : "0"}.`);
  if (lu.std != null) note.push(`Обычно от ${fmt(lu.net - lu.std, 0)} до ${fmt(lu.net + lu.std, 0)} ${pts(lu.net + lu.std)}.`);
  if (!isBest && r.lineups[0]) {
    const diff = lu.net - r.lineups[0].net;
    if (Math.abs(diff) >= 0.05) note.push(`К оптимальному: ${signed(diff)}.`);
  }
  $("#summary").innerHTML = `
    <div class="summary-points">${fmt(lu.net)}<small>${pts(lu.net)} в прогнозе</small></div>
    <div class="summary-side"><b>${fmt(lu.cost)} $M</b><br>${unlimited ? "бюджет без лимита" : `остаток ${fmt(left)}`}</div>
    ${note.length ? `<div class="summary-note">${note.join(" ")}</div>` : ""}`;

  let html = lu.drivers.map((d, i) => rowHtml(state.byId[d.id], i + 1, d.boost)).join("");
  html += `<div class="tower-sep">Конструкторы</div>`;
  html += lu.constructors.map((c, i) => rowHtml(state.byId[c.id], i + 1, 1)).join("");
  tower.innerHTML = html;

  // трансферы — к выбранному варианту
  let tr = r.transfers;
  if (r.current) {
    const team = new Set(state.settings.team);
    const ids = new Set([...lu.drivers, ...lu.constructors].map((x) => x.id));
    tr = {
      out: [...team].filter((id) => !ids.has(id)),
      in: [...ids].filter((id) => !team.has(id)),
      gain: lu.net - r.current.expected,
    };
  }
  if (tr) {
    let t = `<h2 class="h2">Трансферы</h2>`;
    if (!tr.in.length) {
      t += `<p class="gain flat">Ваш состав уже лучший на этот этап — трансферы не нужны.</p>`;
    } else {
      const outs = tr.out.map((id) => state.byId[id]).sort((a, b) => (a.kind > b.kind ? -1 : 1));
      const ins = tr.in.map((id) => state.byId[id]).sort((a, b) => (a.kind > b.kind ? -1 : 1));
      for (let i = 0; i < Math.max(outs.length, ins.length); i++) {
        const o = outs[i], n = ins[i];
        const cell = (p) => p ? `<div class="swap-cell" style="--team:${p.color}"><b>${esc(p.kind === "driver" ? p.code : p.name)}</b><span>${fmt(p.expected)}</span></div>` : "<div></div>";
        t += `<div class="swap">${cell(o)}<span class="swap-arrow" aria-label="заменить на">→</span>${cell(n)}</div>`;
      }
      const cls = tr.gain >= 3 ? "up" : "flat";
      const hint = tr.gain < 3 ? " — выигрыш небольшой, трансферы можно приберечь" : "";
      t += `<p class="gain ${cls}">${signed(tr.gain)} ${pts(tr.gain)} к текущему составу${hint}</p>`;
    }
    $("#transfers").innerHTML = `<div class="block">${t}</div>`;
  } else if (!r.teamValid && state.settings.team.length) {
    $("#transfers").innerHTML = `<p class="warn">Чтобы посчитать трансферы, отметьте во вкладке «Мой состав» ровно 5 гонщиков и 2 конструктора.</p>`;
  } else {
    $("#transfers").innerHTML = `<p class="warn">Это лучший состав с нуля. Отметьте свой состав во вкладке «Мой состав», чтобы получить трансферы.</p>`;
  }

  // альтернативы (только для оптимального)
  if (isBest && r.lineups.length > 1) {
    const alts = r.lineups.slice(1).map((l) => {
      const codes = [...l.drivers, ...l.constructors].map((x) => {
        const p = state.byId[x.id];
        const label = p.kind === "driver" ? p.code : p.name;
        return `<span class="alt-code" style="--team:${p.color}">${esc(label)}${x.boost > 1 ? " ×" + x.boost : ""}</span>`;
      }).join("");
      return `<div class="alt"><div class="alt-codes">${codes}</div><span class="alt-pts">${fmt(l.net)}</span></div>`;
    }).join("");
    $("#alternatives").innerHTML = `<div class="block"><h2 class="h2">Почти так же хорошо</h2>${alts}</div>
      <p class="method">Прогноз — смесь последней формы и среднего за сезон по официальным очкам F1 Fantasy, с поправкой на темп в практиках этого уик-энда и погоду. Перебираются все допустимые составы; DRS ставится на лучшего гонщика.</p>`;
  } else $("#alternatives").innerHTML = "";

  if (state.data.warnings && state.data.warnings.length) {
    $("#alternatives").insertAdjacentHTML("beforeend", `<p class="warn">${state.data.warnings.map(esc).join("<br>")}</p>`);
  }
}

/* ------------------------------------------------------------ вкладка «Мой состав» */
function renderPicker() {
  const sel = new Set(state.settings.team);
  const players = state.data.players;
  const nD = players.filter((p) => p.kind === "driver" && sel.has(p.id)).length;
  const nC = players.filter((p) => p.kind === "constructor" && sel.has(p.id)).length;
  $("#counters").innerHTML = `<span class="${nD === 5 ? "done" : ""}">Гонщики ${nD}/5</span><span class="${nC === 2 ? "done" : ""}">Конструкторы ${nC}/2</span>`;

  const chip = (p, full) => {
    const on = sel.has(p.id);
    return `<button type="button" class="chip" style="--team:${p.color}" data-id="${p.id}" aria-pressed="${on}" ${!on && full ? "disabled" : ""}>
      <b>${esc(p.kind === "driver" ? p.code : p.name)}</b><span>${fmt(p.price)} $M</span></button>`;
  };
  const byPrice = (a, b) => b.price - a.price;
  $("#pick-drivers").innerHTML = players.filter((p) => p.kind === "driver").sort(byPrice).map((p) => chip(p, nD >= 5)).join("");
  $("#pick-cons").innerHTML = players.filter((p) => p.kind === "constructor").sort(byPrice).map((p) => chip(p, nC >= 2)).join("");

  $("#bank").value = state.settings.bank;
  $("#ft-value").textContent = state.settings.freeTransfers ?? state.data.gameday.freeTransfers;
  $("#chips").innerHTML = state.data.chips.map((c) =>
    `<button type="button" role="radio" data-chip="${c}" aria-checked="${state.settings.chip === c}">${CHIP_NAMES[c] || c}</button>`).join("");
  updateMainButton(nD, nC);
}

function teamCounts() {
  const sel = new Set(state.settings.team);
  const ps = state.data.players;
  return [ps.filter((p) => p.kind === "driver" && sel.has(p.id)).length, ps.filter((p) => p.kind === "constructor" && sel.has(p.id)).length];
}

function runLabel(nD, nC) {
  if (nD === 5 && nC === 2) return "Подобрать трансферы";
  if (nD === 0 && nC === 0) return "Подобрать состав с нуля";
  return `Отметьте ещё ${5 - nD + 2 - nC}`;
}

function updateMainButton(nD, nC) {
  const label = runLabel(nD, nC);
  const ready = (nD === 5 && nC === 2) || (nD === 0 && nC === 0);
  const btn = $("#run-team");
  btn.textContent = label;
  btn.disabled = !ready;
  if (!inTelegram || !tg.MainButton) return;
  const visible = currentTab === "team";
  tg.MainButton.setParams({ text: label, color: "#d7263d", text_color: "#ffffff", is_active: ready, is_visible: visible });
}

/* ------------------------------------------------------------ вкладка «Игроки» */
function renderBoard() {
  const lock = new Set(state.settings.lock), excl = new Set(state.settings.exclude);
  const list = state.data.players.filter((p) => p.kind === state.kind).slice();
  list.sort((a, b) => (state.sort === "price" ? b.price - a.price : state.sort === "ppm" ? b.ppm - a.ppm : b.expected - a.expected));
  const max = Math.max(1, ...list.map((p) => p.expected));
  $("#board").innerHTML = list.map((p, i) => {
    const w = Math.max(0, (p.expected / max) * 100);
    const cls = (v) => (v > 0.05 ? "pos" : v < -0.05 ? "neg" : "");
    const flags = (lock.has(p.id) ? `<span class="flag-lock">всегда</span>` : "") + (excl.has(p.id) ? `<span class="flag-excl">не брать</span>` : "");
    const delta = p.priceDelta ? ` (${p.priceDelta > 0 ? "+" : "−"}${Math.abs(p.priceDelta).toFixed(1)})` : "";
    return `<li class="prow ${state.open === p.id ? "is-open" : ""}" style="--team:${p.color}">
      <button type="button" data-open="${p.id}" aria-expanded="${state.open === p.id}">
        <span class="row-pos">${i + 1}</span><span class="row-strip"></span>
        <span><span class="row-code">${esc(p.code)}</span></span>
        <span><span class="bar"><i style="width:${w}%"></i></span><span class="prow-meta">${fmt(p.price)} $M${delta}, ${fmt(p.ppm, 2)} оч/$M${flags}</span></span>
        <span class="prow-exp ${p.best ? "is-best" : ""}">${fmt(p.expected)}</span>
      </button>
      <div class="detail">
        <dl class="stats">
          <div><dt>Форма</dt><dd>${fmt(p.form)}</dd></div>
          <div><dt>Сезон</dt><dd>${fmt(p.season)}</dd></div>
          <div><dt>Разброс</dt><dd>±${fmt(p.std, 0)}</dd></div>
          <div><dt>Практики${p.practiceRank ? `, ~P${fmt(p.practiceRank, 0)}` : ""}</dt><dd class="${cls(p.practice)}">${signed(p.practice)}</dd></div>
          <div><dt>Прочее</dt><dd class="${cls(p.other)}">${signed(p.other)}</dd></div>
          <div><dt>Выбирают</dt><dd>${p.selected}%</dd></div>
        </dl>
        ${p.notes.length ? `<p class="notes">${p.notes.map(esc).join("; ")}</p>` : ""}
        <div class="detail-actions">
          <button type="button" data-lock="${p.id}" aria-pressed="${lock.has(p.id)}">Всегда брать</button>
          <button type="button" data-excl="${p.id}" aria-pressed="${excl.has(p.id)}">Не брать</button>
        </div>
      </div>
    </li>`;
  }).join("");
}

/* ------------------------------------------------------------ вкладка «Уик-энд» */
function renderWeekend() {
  const d = state.data;
  const days = d.weather;
  const dayName = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" });
  $("#weather").innerHTML = days.length
    ? `<h2 class="h2" style="margin-top:0">Погода на трассе</h2><div class="weather">${days.map((w) =>
        `<div class="wday"><b>${esc(dayName(w.day))}</b><div class="temp">${fmt(w.temp, 0)}°</div>
         <div class="rain ${w.rain >= 45 ? "wet" : ""}">Дождь ${fmt(w.rain, 0)}%</div><div class="prow-meta">Ветер ${fmt(w.wind, 0)} км/ч</div></div>`).join("")}</div>`
    : `<p class="empty">Прогноз погоды появится ближе к уик-энду.</p>`;

  const sessNames = { Qualifying: "Квалификация", Race: "Гонка", "Sprint Qualifying": "Спринт-квалификация", Sprint: "Спринт" };
  const sessions = d.gameday.sessions.slice().sort((a, b) => new Date(a.start) - new Date(b.start));
  $("#sessions").innerHTML = sessions.map((s, i) => {
    const t = new Date(s.start).toLocaleString("ru-RU", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    return `<li class="${i === 0 ? "is-lock" : ""}"><span>${esc(sessNames[s.name] || s.name)}</span><span>${esc(t)}</span></li>`;
  }).join("");

  if (!d.practice.length) {
    $("#fp-switch").innerHTML = "";
    $("#fp").innerHTML = `<li class="empty">Практики ещё не начались — прогноз опирается на форму и сезон.</li>`;
  } else {
    state.fp = Math.min(state.fp, d.practice.length - 1);
    $("#fp-switch").innerHTML = d.practice.map((s, i) => `<button type="button" data-fp="${i}" class="${i === state.fp ? "is-on" : ""}">${esc(s.name)}</button>`).join("");
    const codes = {};
    d.players.forEach((p) => { if (p.kind === "driver") codes[p.code] = p; });
    $("#fp").innerHTML = d.practice[state.fp].results.map((r) => {
      const p = codes[r.code];
      const gap = r.pos === 1 ? "лучший круг" : r.gap != null ? `+${r.gap.toFixed(2)}%` : "без времени";
      return `<li style="--team:${p ? p.color : "var(--muted)"}"><span class="row-pos">${r.pos}</span><span class="row-strip"></span>
        <span><b class="row-code" style="font-size:17px">${esc(r.code)}</b> <span class="prow-meta">${r.laps} кр.</span></span><span class="gap">${gap}</span></li>`;
    }).join("");
  }

  const news = d.news.filter((n) => n.mentions.length || n.tags.length);
  $("#news").innerHTML = news.length ? news.map((n) => {
    const tags = n.tags.map((t) => { const [label, c] = TAGS[t] || [t, ""]; return `<span class="tag ${c}">${esc(label)}</span>`; }).join("");
    const who = n.mentions.map((m) => `<span class="tag">${esc(m)}</span>`).join("");
    return `<li><a href="${esc(n.link)}" data-link="${esc(n.link)}"><b>${esc(n.title)}</b><p>${esc(n.text)}</p><div class="tags">${tags}${who}</div></a></li>`;
  }).join("") : `<li class="empty">Свежих новостей по командам нет.</li>`;
}

/* ------------------------------------------------------------ расчёт */
async function optimize(showToast) {
  const s = state.settings;
  const body = {
    team: s.team,
    bank: s.bank === "" ? null : Number(s.bank),
    freeTransfers: s.freeTransfers ?? state.data.gameday.freeTransfers,
    chip: s.chip,
    lock: s.lock,
    exclude: s.exclude,
    top: 5,
    profiles: true,
  };
  try {
    state.result = await api("/api/optimize", body);
    renderLineup();
    if (showToast) {
      haptic("success");
      toast(state.result.transfers ? "Трансферы подобраны" : "Состав подобран");
    }
  } catch (e) {
    haptic("error");
    toast(e.message);
  }
}

function save() { store.save(state.settings); }

/* ------------------------------------------------------------ навигация */
let currentTab = "lineup";
function showTab(name) {
  currentTab = name;
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("is-active", p.id === `tab-${name}`));
  document.querySelectorAll(".nav button").forEach((b) => b.classList.toggle("is-on", b.dataset.tab === name));
  if (state.data) updateMainButton(...teamCounts());
  window.scrollTo({ top: 0 });
}

function bind() {
  $("#profiles").addEventListener("click", (e) => {
    const b = e.target.closest("[data-profile]");
    if (b) { state.profile = b.dataset.profile; haptic(); renderLineup(); }
  });
  document.querySelector(".nav").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-tab]");
    if (b) { haptic(); showTab(b.dataset.tab); }
  });

  document.querySelector("#tab-team").addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (c) {
      const id = c.dataset.id;
      const t = new Set(state.settings.team);
      t.has(id) ? t.delete(id) : t.add(id);
      state.settings.team = [...t];
      haptic(); save(); renderPicker();
      return;
    }
    const chipBtn = e.target.closest("[data-chip]");
    if (chipBtn) { state.settings.chip = chipBtn.dataset.chip; haptic(); save(); renderPicker(); }
  });
  $("#bank").addEventListener("input", (e) => { state.settings.bank = e.target.value; save(); });
  const ft = (d) => {
    const v = (state.settings.freeTransfers ?? state.data.gameday.freeTransfers) + d;
    state.settings.freeTransfers = Math.max(0, Math.min(5, v));
    haptic(); save(); renderPicker();
  };
  $("#ft-minus").addEventListener("click", () => ft(-1));
  $("#ft-plus").addEventListener("click", () => ft(1));
  $("#clear-team").addEventListener("click", () => { state.settings.team = []; save(); renderPicker(); });
  const run = async () => {
    const [nD, nC] = teamCounts();
    if (!((nD === 5 && nC === 2) || (nD === 0 && nC === 0))) return;
    if (inTelegram) tg.MainButton.showProgress();
    await optimize(true);
    if (inTelegram) tg.MainButton.hideProgress();
    showTab("lineup");
  };
  $("#run-team").addEventListener("click", run);
  if (inTelegram) tg.MainButton.onClick(run);

  $("#kind-switch").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-kind]");
    if (!b) return;
    state.kind = b.dataset.kind;
    document.querySelectorAll("#kind-switch button").forEach((x) => x.classList.toggle("is-on", x === b));
    haptic(); renderBoard();
  });
  $("#sort").addEventListener("change", (e) => { state.sort = e.target.value; renderBoard(); });
  $("#board").addEventListener("click", (e) => {
    const o = e.target.closest("[data-open]");
    if (o) { state.open = state.open === o.dataset.open ? null : o.dataset.open; renderBoard(); return; }
    const l = e.target.closest("[data-lock]"), x = e.target.closest("[data-excl]");
    if (!l && !x) return;
    const id = (l || x).dataset[l ? "lock" : "excl"];
    const key = l ? "lock" : "exclude", other = l ? "exclude" : "lock";
    const set = new Set(state.settings[key]);
    set.has(id) ? set.delete(id) : set.add(id);
    state.settings[key] = [...set];
    state.settings[other] = state.settings[other].filter((v) => v !== id);
    haptic(); save(); renderBoard(); optimize(false);
    toast(l ? (set.has(id) ? "Будет в каждом составе" : "Закрепление снято") : (set.has(id) ? "Исключён из подбора" : "Снова участвует в подборе"));
  });

  $("#fp-switch").addEventListener("click", (e) => {
    const b = e.target.closest("[data-fp]");
    if (b) { state.fp = Number(b.dataset.fp); haptic(); renderWeekend(); }
  });
  $("#news").addEventListener("click", (e) => {
    const a = e.target.closest("[data-link]");
    if (a && inTelegram && tg.openLink) { e.preventDefault(); tg.openLink(a.dataset.link); }
  });
}

/* ------------------------------------------------------------ старт */
async function init() {
  if (tg) {
    tg.ready();
    tg.expand && tg.expand();
    applyTheme();
    tg.onEvent && tg.onEvent("themeChanged", applyTheme);
  }
  if (inTelegram) document.body.classList.add("tg");
  bind();
  const dataP = api("/api/state");
  dataP.catch(() => {});
  const saved = await store.load();
  if (saved) Object.assign(state.settings, saved);
  try {
    state.data = await dataP;
  } catch (e) {
    $("#gp-name").textContent = "Нет связи с сервером";
    $("#tower").innerHTML = `<p class="empty">${esc(e.message)}. Закройте и откройте приложение ещё раз.</p>`;
    return;
  }
  state.data.players.forEach((p) => (state.byId[p.id] = p));
  const valid = new Set(Object.keys(state.byId));
  ["team", "lock", "exclude"].forEach((k) => (state.settings[k] = (state.settings[k] || []).filter((id) => valid.has(id))));
  renderHero();
  renderPicker();
  renderBoard();
  renderWeekend();
  await optimize(false);
}

init();
