// Mockup data and behaviour. In the real app the server fills these pages
// (FastAPI + Jinja2); here a little JavaScript fakes it so every screen can be clicked.

const CARDS = [
  { name: "Treasure Hunter", code: "SFD · 130/221", set: "SFD", no: 130, type: "Unit", rarity: "Common", domain: "chaos", qty: 1, img: "img/c4e1bf257379b4612a1c58f0480480d9b698196c-744x1039.jpg" },
  { name: "Lunar Boon", code: "UNL · 125/219", set: "UNL", no: 125, type: "Spell", rarity: "Common", domain: "chaos", qty: 1, img: "img/7dc31cec93a355ba52b8cf2ca0b232a0edd57586-744x1039.jpg" },
  { name: "Heedless Resurrection", code: "UNL · 142/219", set: "UNL", no: 142, type: "Spell", rarity: "Rare", domain: "chaos", qty: 1, img: "img/92419d138824a7d46155b59f0e5903196d68d9f7-744x1039.jpg" },
  { name: "Bewitching Spirit", code: "UNL · 121/219", set: "UNL", no: 121, type: "Unit", rarity: "Common", domain: "chaos", qty: 3, img: "img/a771917dea98b137c3f4a13e4967dccf9ee445e5-744x1039.jpg" },
  { name: "Gust Monk", code: "VEN · 101/166", set: "VEN", no: 101, type: "Unit", rarity: "Uncommon", domain: "chaos", qty: 2, img: "img/93a194c0c1f055c0b3bc3c0717cbe488749fed92-744x1039.jpg" },
  { name: "Altar to Unity", code: "OGN · 275/298", set: "OGN", no: 275, type: "Battlefield", rarity: "Uncommon", domain: "colorless", qty: 1, img: "img/2392529560dc9af72596c6fc65b4c0356bbc44d1-1038x744.jpg" },
  { name: "Eye of the Herald", code: "SFD · 153/221", set: "SFD", no: 153, type: "Gear", rarity: "Common", domain: "order", qty: 2, img: "img/fc3e26e0e4ff94de360f1163c41641daf81c1900-744x1039.jpg" },
  { name: "Dauntless Vanguard", code: "SFD · 093/221", set: "SFD", no: 93, type: "Unit", rarity: "Common", domain: "body", qty: 4, img: "img/cb19a57b58370952cb37fff27375826d5c274129-744x1039.jpg" },
  { name: "Loyal Pup", code: "SFD · 126/221", set: "SFD", no: 126, type: "Unit", rarity: "Common", domain: "chaos", qty: 2, img: "img/2f15c4508900636e1560fa0e8832aff6b3160d0f-744x1039.jpg" },
  { name: "Kadregrin the Infernal", code: "OGN · 038/298", set: "OGN", no: 38, type: "Unit", rarity: "Epic", domain: "fury", qty: 1, img: "img/733c32b1fccc7e2983cbb3586358152f90a6df04-744x1039.jpg" },
  { name: "Seal of Rage", code: "OGN · 040/298", set: "OGN", no: 40, type: "Gear", rarity: "Uncommon", domain: "fury", qty: 2, img: "img/fbdd14adb40b0ca46b89f476a356fa21413d812e-744x1039.jpg" },
  { name: "Volibear, Furious", code: "OGN · 041/298", set: "OGN", no: 41, type: "Unit", rarity: "Rare", domain: "fury", qty: 1, img: "img/c9165d49b8caae9a856433cd5151e8b368eb80b5-744x1039.jpg" },
  { name: "Kai'Sa, Survivor", code: "OGN · 039/298", set: "OGN", no: 39, type: "Unit", rarity: "Rare", domain: "fury", qty: 3, img: "img/3d942c02ad4e96a36dba14d663c5105bb6614500-744x1039.jpg" },
];

const DOMAINS = ["fury", "calm", "mind", "body", "chaos", "order", "colorless"];
const RARITY_ORDER = ["Common", "Uncommon", "Rare", "Epic", "Showcase", "Promo"];
const RARITY_COLOUR = {
  Common: "var(--text-muted)", Uncommon: "var(--calm)", Rare: "var(--mind)",
  Epic: "var(--chaos)", Showcase: "var(--order)", Promo: "var(--fury)",
};

// What `identify` really said about IMG_9360 (crops are real output of the AI detector).
// All 5 were confident; card 4 is shown as "unsure" on purpose, to show the amber style.
const SCAN = [
  { crop: "img/scan-1.jpg", card: 0, how: "read the printed code ‘SFD·130/221’", sure: true, also: ["Treasure Hunter (OPP #130, Promo): same picture"] },
  { crop: "img/scan-2.jpg", card: 1, how: "read the printed code ‘UNL·125/219’", sure: true, also: ["Lunar Boon (OPP #125, Promo): same picture"] },
  { crop: "img/scan-3.jpg", card: 2, how: "read the printed code ‘UNL·142/219’", sure: true, also: [] },
  { crop: "img/scan-4.jpg", card: 3, how: "example of an unsure picture match · score 0.46", sure: false, also: [] },
  { crop: "img/scan-5.jpg", card: 4, how: "read the printed code ‘VEN·101/166·P·EN’", sure: true, also: [] },
];

const cap = (s) => s[0].toUpperCase() + s.slice(1);
const $ = (id) => document.getElementById(id);

function tileHtml(card, index) {
  const art = card.img
    ? `<img src="${card.img}" alt="${card.name}, ${card.code}" loading="lazy">`
    : `<span class="muted small" style="padding:8px;text-align:center">${card.name}</span>`;
  return `<button class="tile" style="--domain:var(--${card.domain});padding:0;text-align:left;color:inherit;font:inherit" data-card="${index}">
      <div class="art">${art}</div>
      ${card.qty > 1 ? `<span class="qty">×${card.qty}</span>` : ""}
      <div class="meta"><div class="name">${card.name}</div><div class="code">${card.code}</div></div>
    </button>`;
}

// ---------- Collection page ----------
const activeDomains = new Set();

function renderChips() {
  $("domain-chips").innerHTML = DOMAINS.map(
    (d) => `<button class="chip" type="button" style="--domain:var(--${d})" aria-pressed="${activeDomains.has(d)}" data-domain="${d}">${cap(d)}</button>`
  ).join("");
}

function renderGrid() {
  const text = $("search").value.trim().toLowerCase();
  const type = $("type").value;
  const sort = $("sort").value;
  let shown = CARDS.map((card, index) => ({ card, index })).filter(({ card }) =>
    (!text || card.name.toLowerCase().includes(text)) &&
    (!type || card.type === type) &&
    (activeDomains.size === 0 || activeDomains.has(card.domain))
  );
  const by = {
    name: (a, b) => a.card.name.localeCompare(b.card.name),
    set: (a, b) => a.card.set.localeCompare(b.card.set) || a.card.no - b.card.no,
    rarity: (a, b) => RARITY_ORDER.indexOf(b.card.rarity) - RARITY_ORDER.indexOf(a.card.rarity),
    qty: (a, b) => b.card.qty - a.card.qty,
  };
  shown.sort(by[sort]);
  const total = shown.reduce((sum, { card }) => sum + card.qty, 0);
  $("summary").textContent = `${total} cards · ${shown.length} unique`;
  $("grid").innerHTML = shown.length
    ? shown.map(({ card, index }) => tileHtml(card, index)).join("")
    : `<div class="empty" style="grid-column:1/-1">No cards match. Try clearing a filter.</div>`;
}

$("domain-chips").addEventListener("click", (event) => {
  const chip = event.target.closest(".chip");
  if (!chip) return;
  const d = chip.dataset.domain;
  activeDomains.has(d) ? activeDomains.delete(d) : activeDomains.add(d);
  renderChips();
  renderGrid();
});
["search", "sort", "type"].forEach((id) => $(id).addEventListener("input", renderGrid));

// ---------- Card detail ----------
$("grid").addEventListener("click", (event) => {
  const tile = event.target.closest(".tile");
  if (!tile) return;
  const card = CARDS[Number(tile.dataset.card)];
  const dialog = $("detail");
  dialog.innerHTML = `
    <div class="detail" style="--domain:var(--${card.domain})">
      ${card.img ? `<img src="${card.img}" alt="${card.name}">` : ""}
      <div>
        <h2 style="font-size:var(--fs-xl)">${card.name}</h2>
        <p><span class="chip" aria-pressed="true" style="--domain:var(--${card.domain});cursor:default">${cap(card.domain)}</span></p>
        <dl class="facts">
          <dt>Code</dt><dd>${card.code}</dd>
          <dt>Type</dt><dd>${card.type}</dd>
          <dt>Rarity</dt><dd><span class="rarity" style="--rarity:${RARITY_COLOUR[card.rarity]};color:var(--text)">${card.rarity}</span></dd>
        </dl>
        <p class="small muted" style="margin-bottom:var(--space-2)">Copies owned</p>
        <div style="display:flex;gap:var(--space-3);flex-wrap:wrap">
          <div class="stepper"><button type="button" data-step="-1" aria-label="One fewer">−</button><output>${card.qty}</output><button type="button" data-step="1" aria-label="One more">+</button></div>
          <button class="btn" type="button" onclick="this.closest('dialog').close()">Done</button>
        </div>
      </div>
    </div>`;
  dialog.querySelectorAll("[data-step]").forEach((button) =>
    button.addEventListener("click", () => {
      card.qty = Math.max(0, card.qty + Number(button.dataset.step));
      dialog.querySelector("output").textContent = card.qty;
      renderGrid();
      renderStats();
    })
  );
  dialog.showModal();
});
$("detail").addEventListener("click", (event) => {
  if (event.target === $("detail")) $("detail").close(); // click outside closes
});

// ---------- Review page ----------
function renderReview() {
  $("review-list").innerHTML = SCAN.map((found, n) => {
    const card = CARDS[found.card];
    const options = [`${card.name} (${card.set} #${card.no}, ${card.rarity})`, ...found.also];
    return `<section class="panel review-card ${found.sure ? "" : "unsure"}">
        <header><b>Card ${n + 1}</b>${found.sure ? '<span class="badge ok">Confident</span>' : '<span class="badge warn">Check this one</span>'}</header>
        <div class="compare">
          <figure><img class="photo-crop" src="${found.crop}" onerror="this.onerror=null;this.src='${card.img}'" alt="Card ${n + 1} as photographed"><figcaption>Your photo</figcaption></figure>
          <figure><img src="${card.img}" alt="${card.name}"><figcaption>Best match</figcaption></figure>
        </div>
        <fieldset class="choices" style="border:0;padding:0;margin:0">
          <legend class="sr-only" style="position:absolute;left:-9999px">Choose the card</legend>
          ${options.map((label, i) => `<label class="choice"><input type="radio" name="card-${n}" ${i === 0 ? "checked" : ""}> ${label}</label>`).join("")}
          <label class="choice"><input type="radio" name="card-${n}"> <span class="muted">Skip this card</span></label>
          <label class="choice"><input type="radio" name="card-${n}"> <input type="search" placeholder="Search by name…" aria-label="Search by name" style="min-height:36px"></label>
        </fieldset>
        <p class="how">How: ${found.how}</p>
      </section>`;
  }).join("");
  const sure = SCAN.filter((f) => f.sure).length;
  $("review-ok").textContent = `${SCAN.length} cards found, ${sure} confident.`;
  $("review-count").textContent = `${SCAN.length} cards selected`;
}

// ---------- Scan page stats ----------
function renderStats() {
  $("stat-total").textContent = CARDS.reduce((sum, card) => sum + card.qty, 0);
  $("stat-unique").textContent = CARDS.filter((card) => card.qty > 0).length;
}

// ---------- Style guide ----------
function swatches(id, names) {
  const style = getComputedStyle(document.documentElement);
  $(id).innerHTML = names.map((n) =>
    `<div class="swatch" style="--c:var(--${n})"><div></div><p>${n}<br><code>${style.getPropertyValue("--" + n).trim()}</code></p></div>`
  ).join("");
}

// ---------- Page switching (the real app uses one URL per page) ----------
function show() {
  const [page, owner] = (location.hash.slice(1) || "collection").split("/");
  document.querySelectorAll(".page").forEach((el) => el.classList.toggle("active", el.id === `page-${page}`));
  const tab = page === "review" ? "scan" : owner ? "shared" : page;
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === tab));
  if (page === "collection") {
    $("collection-title").textContent = owner ? `${owner}'s collection` : "My collection";
    $("owner-banner").innerHTML = owner
      ? `<div class="banner"><span class="badge ${owner === "sam" ? "edit" : "view"}">${owner === "sam" ? "Edit" : "View only"}</span><span class="small">You're looking at <b>${owner}</b>'s collection.</span></div>`
      : "";
  }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", show);

$("photo").addEventListener("change", () => (location.hash = "review"));
renderChips();
renderGrid();
renderReview();
renderStats();
swatches("sw-base", ["bg", "surface-1", "surface-2", "border", "text", "text-muted"]);
swatches("sw-accent", ["accent", "accent-hover", "success", "warning", "danger"]);
swatches("sw-domain", DOMAINS);
show();
