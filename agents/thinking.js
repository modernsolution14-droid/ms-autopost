/* The "Thinking" tab: draws every agent decision as a flow chart (abhay, 24 Dec).
   Data: ms-brain plans/decisions.jsonl (python -m msbrain.decide) + data/ledger.json for how the reels did.
   holes() mirrors msbrain/decide.py holes(): an empty box is shown as a hole, never hidden. No data lives in this file. */
window.Thinking = (() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const WHO = {watch: "Strategist", growth: "Growth lead", scout: "Tech scout", campaign: "Campaign planner", reelmaker: "Reel Maker", seo: "SEO scout", analyst: "Pattern Analyst", student: "Reel student", checker: "Reel checker", desk: "Telegram desk", chat: "Claude in chat", abhay: "You"};
  const OPEN = ["proposed", "running", "waiting"];
  const ST = {proposed: ["Not decided yet", "c-warn"], running: ["Testing now", "c-run"], waiting: ["Waiting for you", "c-clay"],
    worked: ["Worked", "c-ok"], failed: ["Didn't work", "c-bad"], unclear: ["Can't tell", "c-warn"], stopped: ["Stopped", "c-bad"]};
  const BOX = {saw: "What we saw", options: "What we could do", because: "Why this one", decided: "What we decided", did: "What we changed", check: "How we will know", result: "What happened"};
  const NEED = {saw: "No measured fact written down", options: "No second option, or no reason why it lost", because: "No reason written down",
    decided: "Not written down", did: "Not written down", check: "Missing: ", result: "The check date has passed and nobody wrote the result"};
  const CHECK = [["win", "what counts as a win"], ["stop", "what would prove us wrong"], ["by", "a date"]];
  const MO = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const isDate = s => /^\d{4}-\d{2}-\d{2}$/.test(s || "");
  const has = s => String(s ?? "").trim() !== "";
  const day = s => isDate((s || "").slice(0, 10)) ? +s.slice(8, 10) + " " + MO[+s.slice(5, 7) - 1] : s || "";
  const today = () => new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10); // the date in India

  function fold(jsonl) { // events -> one record per decision, like decide.book()
    const out = new Map();
    for (const line of String(jsonl || "").split("\n")) {
      let e; try { e = JSON.parse(line); } catch (x) { continue; }
      if (!e || !e.id) continue;
      const d = out.get(e.id);
      if (e.ev === "new" && !d) out.set(e.id, {...e, saw: [...(e.saw || [])], did: [...(e.did || [])], reels: [...(e.reels || [])], status: e.status || "running"});
      else if (d && e.ev === "add") {
        d.saw.push(...(e.saw || []).map(x => ({...x, later: e.at}))); d.did.push(...(e.did || []));
        for (const r of e.reels || []) if (!d.reels.includes(r)) d.reels.push(r);
      }
      else if (d && e.ev === "fill") { d.check = {...d.check, ...e.check}; d.options = [...(d.options || []), ...(e.options || [])]; }
      else if (d && e.ev === "status") { d.status = e.status; d.status_note = e.text; }
      else if (d && e.ev === "result") { d.status = e.verdict; d.result = e; }
    }
    return [...out.values()];
  }

  function holes(d, now = today()) {
    const o = d.options || [], c = d.check || {}, out = [];
    if (!d.saw.some(s => s.sure === "measured" && s.ref)) out.push("saw");
    if (o.length < 2 || o.filter(x => x.chosen).length !== 1 || o.some(x => !x.chosen && !x.why_not)) out.push("options");
    for (const k of ["because", "decided"]) if (!has(d[k])) out.push(k);
    if (!d.did.length && !["proposed", "waiting"].includes(d.status)) out.push("did");
    if (!CHECK.every(([k]) => has(c[k]))) out.push("check");
    if (d.status === "running" && !d.result && isDate(c.by) && c.by < now) out.push("result");
    return out;
  }

  const CSS = `
.th-sum{display:grid;gap:14px}
.th-big{font-size:clamp(22px,5vw,30px);font-weight:800;line-height:1.12;letter-spacing:-.02em;margin:0}
.th-bars{display:grid;grid-template-columns:max-content minmax(0,1fr) max-content;gap:7px 12px;align-items:center;font-size:14px}
.th-bars .t{height:9px;border-radius:9px;background:#e6b3aa;overflow:hidden}.th-bars .t i{display:block;height:100%;background:var(--ok)}
.th-bars b{font-variant-numeric:tabular-nums}
.th-t,.th-t ul{list-style:none;margin:0;padding:0}
.th-t>li+li{margin-top:22px;padding-top:22px;border-top:1px solid var(--line)}
.th-t ul{margin-left:16px}.th-t ul>li{position:relative;padding:14px 0 0 26px}
.th-t ul>li::before{content:"";position:absolute;left:0;top:0;bottom:0;border-left:2px solid #a89c8a}.th-t ul>li:last-child::before{bottom:auto;height:37px}
.th-t ul>li::after{content:"";position:absolute;left:0;top:36px;width:18px;border-top:2px solid #a89c8a}
.th-t ul>li>.th-n::before{content:"";position:absolute;left:-10px;top:17px;border:5px solid transparent;border-left:8px solid #8c8172;border-right:0}
.th-solo{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,230px),1fr));gap:10px}.th-solo .th-n{max-width:none}
.th-n{position:relative;display:block;width:100%;max-width:430px;text-align:left;background:#fff;border:1.5px solid var(--line);border-radius:12px;padding:9px 11px;cursor:pointer;font-size:14px;line-height:1.25;font-weight:600;min-height:44px}
.th-n small{display:block;font-weight:500;color:var(--mute);font-size:12.5px;margin-top:3px}
.th-n:hover{border-color:var(--ink)}.th-n:focus-visible,.th-c summary:focus-visible{outline:3px solid var(--clay);outline-offset:2px}
.th-n.worked{border-color:#a9cdb4;background:var(--okbg)}.th-n.failed,.th-n.stopped{border-color:#e0958b;background:var(--badbg)}.th-n.unclear{border-color:#e3bf72;background:var(--warnbg)}
.th-n.running{border-color:#7fb0dc}.th-n.waiting{border-color:var(--clay)}.th-n.proposed{border-style:dashed;border-color:#a3998a}
.th-rl{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;padding:9px 0;border-bottom:1px solid var(--line);font-size:14.5px}.th-rl:last-child{border:0}
.th-rl p{grid-column:1/-1;margin:0;color:var(--mute);font-size:13.5px}
.th-c{background:var(--card);border:1px solid var(--line);border-radius:18px;margin:0 0 10px;scroll-margin-top:76px}
.th-c summary{list-style:none;cursor:pointer;padding:14px 16px;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:start;border-radius:18px}
.th-c summary::-webkit-details-marker{display:none}.th-c summary b{font-size:16.5px;line-height:1.25}.th-c summary .sub{grid-column:1/-1}
.th-f{padding:4px 16px 18px;max-width:660px}
.th-b{position:relative;background:#fff;border:1.5px solid var(--line);border-radius:14px;padding:11px 14px;font-size:15px}
.th-b+.th-b{margin-top:28px}
.th-b+.th-b::before{content:"";position:absolute;left:26px;top:-28px;height:18px;width:2px;background:#8c8172}
.th-b+.th-b::after{content:"";position:absolute;left:21px;top:-11px;border:6px solid transparent;border-top:8px solid #8c8172;border-bottom:0}
.th-b h4{margin:0 0 5px;font-size:13px;font-weight:700;color:var(--mute)}
.th-b p{margin:0}.th-b ul{margin:0;padding:0;list-style:none;display:grid;gap:8px}
.th-b.dec{background:var(--ink);border-color:var(--ink);color:#fff}.th-b.dec h4{color:#cfc6b8}.th-b.dec p{font-weight:600;font-size:16.5px;line-height:1.35}
.th-b.hole{border:2px dashed var(--bad);background:#fdf3f0}
.th-b .th-miss{color:var(--bad);font-weight:600;font-size:14px;margin-top:7px}
.th-src{font-size:12.5px;color:var(--mute);overflow-wrap:anywhere}
.th-s{font-size:12.5px;font-weight:600;border-radius:6px;padding:1px 6px;background:#ebe4d7;color:var(--mute);margin-right:6px}.th-s.measured{background:var(--okbg);color:var(--ok)}
.th-o{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr));gap:8px}
.th-o div{border:1.5px dashed #cbbfac;border-radius:11px;padding:9px 11px;font-size:14.5px;color:var(--mute);background:#fff}
.th-o div.y{border:2px solid var(--ok);background:var(--okbg);color:var(--ink);font-weight:600}
.th-o small{display:block;font-size:13px;margin-top:3px;font-weight:500}
.th-k{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:5px 12px}.th-k i{font-style:normal;color:var(--mute)}
.th-links{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 0;font-size:14px;align-items:center}.th-links.up{margin:0 0 14px}
.th-links button{border:1px solid var(--line);background:#fff;border-radius:10px;padding:8px 12px;min-height:44px;cursor:pointer;text-align:left}
.th-b .th-x,.th-x{font-size:13.5px;margin-top:8px;color:var(--mute)}`;

  const open = new Set();
  let filter = "all", last = null;
  const chip = s => `<span class="chip ${ST[s]?.[1] || ""}">${esc(ST[s]?.[0] || s)}</span>`;
  const reelName = (dir, by, o) => (by[dir]?.title || o.titles?.[dir] || dir.replace(/^reels\/\d{4}-/, "").replace("/", " ")).replace(/^Dukaan Diaries/, "DD");
  function src(r, o) {
    if (!r) return "";
    if (/^https:\/\//.test(r)) return ` <a class="th-src" href="${esc(r)}" target="_blank" rel="noopener">source</a>`;
    if (r.includes("/") && o.repo) return ` <a class="th-src" href="https://github.com/${esc(o.repo)}/blob/main/${esc(r)}" target="_blank" rel="noopener">${esc(r.split("/").slice(-2).join("/"))}</a>`;
    return ` <span class="th-src">${esc(r)}</span>`;
  }

  function chart(d, all, by, o) {
    const h = holes(d), c = d.check || {}, res = d.result;
    const box = (k, body, cls = "") => {
      const miss = k === "check" ? NEED.check + CHECK.filter(([f]) => !has(c[f])).map(x => x[1]).join(", ") : NEED[k];
      return `<div class="th-b ${cls} ${h.includes(k) ? "hole" : ""}"><h4>${BOX[k]}</h4>${body}${h.includes(k) ? `<p class="th-miss">${esc(miss)}</p>` : ""}</div>`;
    };
    const links = (t, a, cls = "") => a.length ? `<div class="th-links ${cls}"><span class="sub">${t}</span>${a.map(x => `<button data-go="${esc(x.id)}">${esc(x.title)}</button>`).join("")}</div>` : "";
    const done = d.reels.map(r => by[r]).filter(Boolean);
    const facts = done.length ? `<p class="th-x">Its reels, views at 24 h: ${done.map(r => `${esc(reelName(r.dir, by, o))} <b>${esc(r.v24h ?? r.views)}</b>${r.passed == null ? " (not 24 h old yet)" : r.passed ? " passed" : " stalled"}`).join(", ")}</p>` : "";
    const opts = (d.options || []).slice().sort((a, b) => !!b.chosen - !!a.chosen);
    const nothing = {waiting: "Nothing yet, it waits for you", proposed: "Nothing yet, not decided"}[d.status] || "";
    return `<div class="th-f">` + links("Came from", (d.from || []).map(i => all.find(x => x.id === i)).filter(Boolean), "up") + `<div>` +
      box("saw", `<ul>${d.saw.map(s => `<li><span class="th-s ${s.sure === "measured" ? "measured" : ""}">${esc(s.sure)}</span>${s.later ? `<b>Later, ${esc(day(s.later))}:</b> ` : ""}${esc(s.text)}${src(s.ref, o)}</li>`).join("")}</ul>`) +
      box("options", `<div class="th-o">${opts.map(x => `<div class="${x.chosen ? "y" : ""}">${x.chosen ? "✓ " : ""}${esc(x.text)}${x.chosen ? "" : `<small>${x.why_not ? "Not this: " + esc(x.why_not) : "Reason not written down"}</small>`}</div>`).join("")}</div>`) +
      box("because", `<p>${esc(d.because)}</p>`) +
      box("decided", `<p>${esc(d.decided)}</p>`, "dec") +
      box("did", d.did.length ? `<ul>${d.did.map(x => `<li>${esc(x.text)}${src(x.ref, o)}</li>`).join("")}</ul>` : `<p class="muted">${nothing}</p>`) +
      box("check", `<div class="th-k">${[["Win", c.win], ["Stop", c.stop], ["Check on", c.by && day(c.by)]].filter(x => x[1]).map(x => `<i>${x[0]}</i><span>${esc(x[1])}</span>`).join("")}</div>`) +
      box("result", res ? `<p>${chip(d.status)}</p><p style="margin-top:6px">${esc(res.text)}</p>${facts}<p style="margin-top:8px"><b>So now:</b> ${esc(res.next)}</p>`
        : `<p class="muted">${h.includes("result") ? "" : "Not known yet"}</p>${facts}`) +
      `</div>` + links("Led to", all.filter(x => (x.from || []).includes(d.id))) +
      (d.backfill ? `<p class="th-x">Drawn afterwards from the agents' old reports. A red box means the report did not say it.</p>` : "") + `</div>`;
  }

  function render(root, jsonl, ledger, o = {}) {
    if (!root) return;
    const key = JSON.stringify([jsonl, ledger?.built, today()]);
    if (last === key) return; // the page refreshes every 20 s: don't rebuild what he is reading
    last = key;
    if (!document.getElementById("thCss")) { const s = document.createElement("style"); s.id = "thCss"; s.textContent = CSS; document.head.append(s); }
    const all = fold(jsonl), by = Object.fromEntries((ledger?.rows || []).filter(r => r.dir).map(r => [r.dir, r]));
    if (!all.length) { root.innerHTML = `<h2>Thinking</h2><div class="card">No decisions written down yet. The agents add them on their next run.</div>`; return; }
    const H = Object.fromEntries(all.map(d => [d.id, holes(d)])), n = all.length, full = all.filter(d => !H[d.id].length).length;
    const load = {}, kids = id => all.filter(d => (d.from || [])[0] === id), top = all.filter(d => !(d.from || []).length);
    for (const d of all) if (OPEN.includes(d.status)) for (const r of d.reels) (load[r] ||= []).push(d);
    const mixed = Object.entries(load).filter(([r, a]) => a.length > 1 && !by[r]).sort(([a], [b]) => a < b ? -1 : 1);
    const count = w => all.filter(d => d.by === w).length, whos = [...new Set(all.map(d => d.by))].sort((a, b) => count(b) - count(a));
    const bar = k => { const ok = n - all.filter(d => H[d.id].includes(k)).length; return `<span>${BOX[k]}</span><span class="t"><i style="width:${ok / n * 100}%"></i></span><b>${ok} of ${n}</b>`; };
    const node = x => `<button class="th-n ${esc(x.status)}" data-go="${esc(x.id)}">${esc(x.title)}<small>${esc(day(x.at))} · ${esc(WHO[x.by] || x.by)} · ${esc(ST[x.status]?.[0] || x.status)}${(x.from || []).length > 1 ? `<br>Also from: ${esc(x.from.slice(1).map(i => all.find(d => d.id === i)?.title || i).join(" + "))}` : ""}</small></button>`;
    const tree = x => `<li>${node(x)}${kids(x.id).length ? `<ul>${kids(x.id).map(tree).join("")}</ul>` : ""}</li>`;
    const grew = top.filter(x => kids(x.id).length), solo = top.filter(x => !kids(x.id).length);
    const item = d => `<details class="th-c" id="d-${esc(d.id)}" data-by="${esc(d.by)}" data-open="${OPEN.includes(d.status)}"${open.has(d.id) ? " open" : ""}><summary><b>${esc(d.title)}</b>${chip(d.status)}<span class="sub">${esc(WHO[d.by] || d.by)}, ${esc(day(d.at))} · ${H[d.id].length ? H[d.id].length + (H[d.id].length === 1 ? " empty box" : " empty boxes") : "full flow chart"}</span></summary>${chart(d, all, by, o)}</details>`;
    root.innerHTML = `
      <h2>Can our thinking be drawn?</h2><p class="hint">Every decision should fill every box: what we saw, the options, why, what we did, how we will know.</p>
      <div class="card th-sum"><p class="th-big">${full} of ${n} decisions make a full flow chart.</p><div class="th-bars">${["saw", "options", "because", "decided", "did", "check"].map(bar).join("")}</div></div>
      <h2>How one decision led to the next</h2><p class="hint">Follow the arrows down. Tap a box to open its flow chart.</p>
      <div class="card"><ul class="th-t">${grew.map(tree).join("")}</ul></div>
      ${solo.length ? `<h2>Decisions that stand alone</h2><p class="hint">They did not come from an earlier decision, and nothing has followed from them yet.</p><div class="th-solo">${solo.map(node).join("")}</div>` : ""}
      ${mixed.length ? `<h2>Coming reels with more than one unproven change</h2><p class="hint">If one of these passes or stalls, we can't say which change did it.</p>
      <div class="card">${mixed.map(([r, a]) => `<div class="th-rl"><b>${esc(day(r.slice(6, 16)))} · ${esc(reelName(r, by, o))}</b><span class="chip ${a.length > 3 ? "c-bad" : "c-warn"}">${a.length} at once</span><p>${a.map(d => esc(d.title)).join(" · ")}</p></div>`).join("")}</div>` : ""}
      <h2>Every decision as a flow chart</h2><p class="hint">A red dashed box means nobody wrote it down.</p>
      <div class="filters">${[["all", "All"], ["open", "Still open"], ...whos.map(w => [w, WHO[w] || w])].map(([k, t]) => `<button data-tf="${esc(k)}">${esc(t)}</button>`).join("")}</div>
      <div id="thList">${all.slice().sort((a, b) => a.at < b.at ? 1 : -1).map(item).join("")}</div>`;
    const cards = [...root.querySelectorAll("#thList>details")];
    const show = () => {
      for (const x of cards) x.hidden = !(filter === "all" || (filter === "open" ? x.dataset.open === "true" : x.dataset.by === filter));
      root.querySelectorAll("[data-tf]").forEach(b => { b.classList.toggle("on", b.dataset.tf === filter); b.setAttribute("aria-pressed", b.dataset.tf === filter); });
    };
    show();
    for (const x of cards) x.addEventListener("toggle", () => x.open ? open.add(x.id.slice(2)) : open.delete(x.id.slice(2)));
    root.onclick = e => {
      const f = e.target.closest("[data-tf]"); if (f) { filter = f.dataset.tf; show(); return; }
      const g = e.target.closest("[data-go]"), x = g && document.getElementById("d-" + g.dataset.go); if (!x) return;
      filter = "all"; show(); x.open = true;
      x.scrollIntoView({behavior: matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth", block: "start"});
      x.querySelector("summary").focus({preventScroll: true});
    };
  }
  return {render, fold, holes};
})();
