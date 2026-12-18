/* מצפה כנרת | אתר לדוגמה
   הטקסטים: מדפי הוילה בקרויזר חופשות ובכוכב הנופש.
   התמונות: קרויזר חופשות, כוכב הנופש וגוגל מפות. הכתובת, המיקום והדירוג – מגוגל מפות.
   חוות הדעת – מאתר כוכב הנופש. */

const photo = (k) => `img/photos/${k}.jpg`;

// ---------- הגדרות ----------
const BIZ = {
  phone: "",                      // ⚠ לא נמצא מספר טלפון באף מקור – יש להשלים (למשל "050-123-4567")
  wa: "",                         // ⚠ אותו מספר בפורמט בינלאומי (למשל "972501234567")
  host: "יעקב",
  name: "וילת מצפה כנרת",
  lat: 32.7933882, lng: 35.5284006,   // מהסיכה בגוגל מפות
  reviewsUrl: "https://www.google.com/maps/place/?q=place_id:ChIJi5VAHVU_HBURpVJg5OlePDg",
};

// תמונות הפתיחה
const HERO = ["roof-bar", "living-view", "balcony-grill"];

// קרוסלת הוילה (פנים) – כיתוב לפי מה שבתמונה
const SUITE = [
  ["living-room", "הסלון הגדול"], ["dining-hall-2", "חדר האוכל והמטבח"], ["bedroom-1", "חדר שינה זוגי"], ["unit-living", "סלון באחת היחידות"],
  ["kitchen", "המטבח"], ["bedroom-4", "חדר שינה זוגי"], ["hall-warm", "חדר האוכל"], ["bedroom-5", "חדר שינה"],
  ["unit-living-2", "סלון באחת היחידות"], ["kids-room", "חדר ילדים"], ["kitchenette-2", "מטבחון ביחידה"], ["bedroom-warm", "חדר שינה זוגי"],
  ["bath-marble", "חדר רחצה"], ["dining-lounge", "פינת אוכל וישיבה"],
];

// מרפסות, גג וחצר: כותרת + משפט מתוך התיאור שלהם
const YARD = [
  ["roof-bar", "מרפסת הגג", "גג עם מרפסת נוף ענקית ומטורפת – עם עמדת גריל, כסאות שיזוף ונוף פתוח לכנרת ולהרים."],
  ["pool", "בריכה באורך 10 מטר", "חצר קדמית עם בריכה באורך 10 מטר, מוקפת דשא ופינות ישיבה."],
  ["jacuzzi", "ג'קוזי מפנק", "ג'קוזי במרפסת, מול נוף הכנרת."],
  ["games", "שולחנות משחק", "שולחנות פינג-פונג וכדורגל שולחן, דשא סינטטי ונדנדות לבילוי משפחתי וקבוצתי."],
  ["balcony-grill", "מרפסת נוף לכל יחידה", "מרפסות עם נוף קסום לכנרת ולהרים, וזריחות עוצרות נשימה."],
  ["roof-dining", "פינות ישיבה", "חצר רחבה עם פינות ישיבה נעימות, נדנדות וערסלים."],
];

// הגלריה
const GALLERY = [
  ["roof-bar", "out"], ["living-view", "in"], ["pool", "out"], ["bedroom-1", "rooms"], ["living-room", "in"],
  ["balcony-grill", "out"], ["dining-hall", "in"], ["jacuzzi", "out"], ["bedroom-4", "rooms"], ["kinneret-view", "out"],
  ["dining-hall-2", "in"], ["games", "out"], ["bedroom-warm", "rooms"], ["night-exterior", "out"], ["kitchen", "in"],
  ["balcony-view", "out"], ["bedroom-3", "rooms"], ["unit-living", "in"], ["roof-dining", "out"], ["bath-marble", "bath"],
  ["bedroom-5", "rooms"], ["hall-warm", "in"], ["roof-swing", "out"], ["kids-room", "rooms"], ["unit-living-2", "in"],
  ["terrace-lounge", "out"], ["bedroom-14", "rooms"], ["kitchenette-2", "in"], ["balcony-bar", "out"], ["bath-2", "bath"],
  ["bedroom-9", "rooms"], ["dining-lounge", "in"], ["balcony-table", "out"], ["bedroom-12", "rooms"], ["unit-living-3", "in"],
  ["lawn", "out"], ["bedroom-13", "rooms"], ["living-blue", "in"], ["yard-side", "out"], ["shower", "bath"],
  ["bedroom-10", "rooms"], ["unit-living-4", "in"], ["roof-view", "out"], ["bedroom-2", "rooms"], ["hall-warm-2", "in"],
  ["entrance", "out"], ["bedroom-6", "rooms"], ["unit-living-5", "in"], ["exterior-steps", "out"],
  ["bedroom-7", "rooms"], ["kitchenette", "in"], ["view-door", "out"], ["bath-1", "bath"], ["bedroom-8", "rooms"],
  ["bar", "in"], ["bath-3", "bath"], ["bedroom-11", "rooms"], ["dining-table", "in"], ["bath-4", "bath"],
  ["bedroom-detail", "rooms"], ["coffee-nook", "in"], ["bath-5", "bath"], ["armchairs", "in"], ["shower-2", "bath"],
  ["vanity", "bath"], ["bath-6", "bath"], ["towels", "in"], ["bath-7", "bath"],
];
const GAL_TABS = [["all", "הכל"], ["rooms", "חדרי שינה"], ["in", "סלונים ומטבחים"], ["bath", "חדרי רחצה"], ["out", "מרפסות, גג וחצר"]];

// חוות דעת מאתר כוכב הנופש (כפי שנכתבו)
const REVIEWS = [
  ["משפחת רוט", "אפריל 2023", "", "משפחתנו התארחה במשך כל חג הפסח בוילה מצפה כנרת. הנופש היה מושלם! נהננו מוילה ענקית, יפיפיה ויוקרתית, שלא רואים רבות כדוגמתה. הוילה חדשה וגם חדישה בעיצובה, בריהוט שבה ובכל האבזור, בנוסף נשקף ממנה נוף מדהים לכנרת. למרות שהיינו כ30 איש ובמשך 8 ימים, החלוקה של הוילה למעין דירות עם מטבח וסלון קטן לכל משפחה בנוסף למטבח והסלון המרכזיים, מאפשרת גם פרטיות ונוחיות וגם להיות ביחד באוירה משפחתית.. לוילה חצר רחבת ידיים עם שולחנות משחק ובריכה, בקיצור כל מה שצריך כדי להנות.. ברצוני להודות מאוד ליעקב, האחראי על הוילה, שנתן לנו שרות אדיב במיוחד ונענה לכל אורך הדרך לכל בקשה שבקשנו. בודאי נשמח לחזור בעתיד לוילה זו בעז\"ה.", ""],
  ["תהילה וינטרוב", "מאי 2023", "", "היינו בוילה סופש, כל המשפחה המורחבת - באיזור ה-50 איש, היה פשוט מושלם!! אירוח ברמה אחת מעל! הרגישו את ההשקעה והחשיבה לפרטים הכי קטנים בכל דירה ודירה, והעיצוב של הדירה פשוט משגע, מחכים כבר לחזור לשם שוב", ""],
  ["לאה", "יולי 2023", "", "מקום מושלם מכל הבחינות. ממש מומלץ!! נקי אסתטי, מטופח, נוף מהמם לכינרת, היסטרי וכיף!!! מתאים למשפחות ולזוגות", ""],
  ["אבי", "אפריל 2025", "", "היינו 3 לילות קבוצה של 15 איש. מקום יפיפה כמו בתמונות עם נוף מדהים לכנרת. שירות מצוין ונגיש לבתי כנסת חנויות וכו'. אזור שקט ונחמד. ממליץ מאוד", ""],
];

// ---------- עזרים ----------
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const waLink = (text) => `https://wa.me/${BIZ.wa}${text ? "?text=" + encodeURIComponent(text) : ""}`;   // בלי מספר: וואטסאפ נפתח עם ההודעה ובחירת איש קשר
const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

$$("[data-wa]").forEach((a) => { a.href = waLink(a.dataset.wa); a.target = "_blank"; a.rel = "noopener"; });
$$("[data-tel]").forEach((a) => { if (!BIZ.phone) { a.hidden = true; return; } a.href = "tel:" + BIZ.phone.replace(/-/g, ""); if (!a.children.length && !a.textContent.trim()) a.textContent = BIZ.phone; });
$$("[data-tel-wrap]").forEach((s) => { s.hidden = !BIZ.phone; });
$$("[data-reviews]").forEach((a) => { a.href = BIZ.reviewsUrl; a.target = "_blank"; a.rel = "noopener"; });
$("#waze").href = `https://waze.com/ul?ll=${BIZ.lat},${BIZ.lng}&navigate=yes`;
$("#gmaps").href = `https://www.google.com/maps/search/?api=1&query=${BIZ.lat},${BIZ.lng}`;


// ---------- hero intro: split title into letters ----------
(() => {
  const w = $(".hero h1 .word");
  const txt = w.textContent, n = txt.replace(/ /g, "").length; let i = 0;
  w.innerHTML = txt.split(" ").map((word) => `<span class="wd"${/^\d+$/.test(word) ? ' dir="ltr"' : ""}>${[...word].map((c) => `<span class="ch" style="--i:${i++};--n:${n}" aria-hidden="true">${c}</span>`).join("")}</span>`).join(" ");
  document.body.classList.add("intro");
})();

// ---------- header ----------
const head = $(".head");
const onScroll = () => head.classList.toggle("solid", scrollY > innerHeight * 0.6);
addEventListener("scroll", onScroll, { passive: true }); onScroll();

const drawer = $(".drawer");
const openDrawer = (o) => { drawer.classList.toggle("open", o); document.body.classList.toggle("no-scroll", o); $(".burger").setAttribute("aria-expanded", o); if (o) $(".drawer .x").focus(); };
$(".burger").onclick = () => openDrawer(true);
$(".drawer .x").onclick = () => openDrawer(false);
drawer.addEventListener("click", (e) => { if (e.target === drawer || e.target.closest("a")) openDrawer(false); });
addEventListener("keydown", (e) => { if (e.key === "Escape") { openDrawer(false); closeLb(); } });

// ---------- hero slideshow ----------
const hero = $(".hero");
HERO.forEach((k, i) => {
  const d = document.createElement("div");
  d.className = "slide" + (i === 0 ? " on" : "");
  d.style.backgroundImage = `url(${photo(k)})`;
  hero.prepend(d);
});
const slides = $$(".hero .slide").reverse();
let hi = 0;
if (!reduce && slides.length > 1) setInterval(() => { slides[hi].classList.remove("on"); hi = (hi + 1) % slides.length; slides[hi].classList.add("on"); }, 6000);

// ---------- suite carousel ----------
function carousel(root, items, auto) {
  const track = $(".track", root), dots = root.nextElementSibling;
  track.innerHTML = items.map(([k, c]) => `<figure><img src="${photo(k)}" alt="${esc(c)}" loading="lazy"></figure>`).join("");
  dots.innerHTML = items.map((_, i) => `<button aria-label="תמונה ${i + 1}"></button>`).join("");
  const cap = $(".cap span", root);
  let i = 0, t;
  const go = (n) => {
    i = (n + items.length) % items.length;
    track.style.transform = `translateX(${i * 100}%)`;   // RTL: positive moves left
    $$("button", dots).forEach((b, j) => b.classList.toggle("on", j === i));
    if (cap) cap.textContent = items[i][1];
  };
  $(".prev", root).onclick = () => { go(i - 1); reset(); };
  $(".next", root).onclick = () => { go(i + 1); reset(); };
  $$("button", dots).forEach((b, j) => (b.onclick = () => { go(j); reset(); }));
  let x0 = null;
  root.addEventListener("touchstart", (e) => (x0 = e.touches[0].clientX), { passive: true });
  root.addEventListener("touchend", (e) => { if (x0 === null) return; const dx = e.changedTouches[0].clientX - x0; if (Math.abs(dx) > 40) { go(i + (dx > 0 ? 1 : -1)); reset(); } x0 = null; });
  const reset = () => { clearInterval(t); if (auto && !reduce) t = setInterval(() => go(i + 1), auto); };
  go(0); reset();
}
carousel($("#suite-car"), SUITE, 5000);

// ---------- yard split ----------
(() => {
  const pic = $("#yard .pic"), title = $("#yard h3"), text = $("#yard .txt p"), dots = $("#yard .dots"), box = $("#yard .fade-swap");
  pic.innerHTML = YARD.map(([k, h]) => `<img src="${photo(k)}" alt="${esc(h)}" loading="lazy">`).join("");
  dots.innerHTML = YARD.map((_, i) => `<button aria-label="${i + 1}"></button>`).join("");
  const imgs = $$("img", pic); let i = 0, t;
  const go = (n) => {
    i = (n + YARD.length) % YARD.length;
    imgs.forEach((im, j) => im.classList.toggle("on", j === i));
    $$("button", dots).forEach((b, j) => b.classList.toggle("on", j === i));
    box.classList.add("out");
    setTimeout(() => { title.textContent = YARD[i][1]; text.textContent = YARD[i][2]; box.classList.remove("out"); }, 300);
  };
  const reset = () => { clearInterval(t); if (!reduce) t = setInterval(() => go(i + 1), 6500); };
  $("#yard .yprev").onclick = () => { go(i - 1); reset(); };
  $("#yard .ynext").onclick = () => { go(i + 1); reset(); };
  $$("button", dots).forEach((b, j) => (b.onclick = () => { go(j); reset(); }));
  go(0); reset();
})();

// ---------- gallery (tabs) + lightbox ----------
const gal = $(".gal"), FIRST = 9, tabs = $(".gal-tabs"), moreBtn = $("#more");
let shown = GALLERY.map(([k]) => k), expanded = false;
tabs.innerHTML = GAL_TABS.map(([id, t], i) => `<button role="tab" data-tab="${id}" aria-selected="${i === 0}">${t}<small>${id === "all" ? GALLERY.length : GALLERY.filter((g) => g[1] === id).length}</small></button>`).join("");
const drawGal = (tab) => {
  shown = GALLERY.filter((g) => tab === "all" || g[1] === tab).map(([k]) => k);
  const cut = expanded || tab !== "all" ? shown.length : FIRST;
  gal.innerHTML = shown.map((k, i) => `<button data-i="${i}" ${i >= cut ? "hidden" : ""} aria-label="הגדלת תמונה"><img src="${photo(k)}" alt="" loading="lazy"></button>`).join("");
  moreBtn.parentElement.hidden = cut >= shown.length;
};
tabs.addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  $$("button", tabs).forEach((x) => x.setAttribute("aria-selected", x === b));
  drawGal(b.dataset.tab);
});
moreBtn.onclick = () => { expanded = true; $$(".gal [hidden]").forEach((b) => (b.hidden = false)); moreBtn.parentElement.hidden = true; };
drawGal("all");
const lb = $(".lb"), lbImg = $(".lb img"), lbCnt = $(".lb .cnt");
let li = 0, lastFocus;
const showLb = (n) => { li = (n + shown.length) % shown.length; lbImg.src = photo(shown[li]); lbCnt.textContent = `${li + 1} / ${shown.length}`; };
function closeLb() { if (!lb.classList.contains("open")) return; lb.classList.remove("open"); document.body.classList.remove("no-scroll"); lastFocus && lastFocus.focus(); }
gal.addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; lastFocus = b; showLb(+b.dataset.i); lb.classList.add("open"); document.body.classList.add("no-scroll"); $(".lb .x").focus(); });
$(".lb .x").onclick = closeLb;
$(".lb .pv").onclick = () => showLb(li - 1);
$(".lb .nx").onclick = () => showLb(li + 1);
lb.addEventListener("click", (e) => { if (e.target === lb) closeLb(); });
addEventListener("keydown", (e) => { if (!lb.classList.contains("open")) return; if (e.key === "ArrowLeft") showLb(li + 1); if (e.key === "ArrowRight") showLb(li - 1); });

// ---------- reviews ----------
(() => {
  const row = $(".revs .row");
  row.innerHTML = REVIEWS.map(([n, d, h, t, r]) => `
    <article class="rv">
      <div class="q">”</div>
      ${h ? `<h4>${esc(h)}</h4>` : ""}
      <p>${esc(t)}</p>
      <button class="rd" hidden>להמשך קריאה</button>
      ${r ? `<div class="reply"><b>תגובת ${BIZ.host}:</b> ${esc(r)}</div>` : ""}
      <div class="who"><div class="av">${esc(n.trim()[0])}</div><div class="nm">${esc(n)}</div><div class="stars" aria-label="5 מתוך 5">★★★★★</div>${d ? `<div class="dt">${d}</div>` : ""}</div>
    </article>`).join("");
  $$(".rv").forEach((c) => {
    const p = $("p", c), b = $(".rd", c);
    requestAnimationFrame(() => { if (p.scrollHeight > p.clientHeight + 2) b.hidden = false; });
    b.onclick = () => { c.classList.toggle("open"); b.textContent = c.classList.contains("open") ? "סגירה" : "להמשך קריאה"; };
  });
  const dots = $(".revs + .dots");
  let i = 0;
  const per = () => (innerWidth <= 600 ? 1 : innerWidth <= 900 ? 2 : 3);
  const pages = () => Math.max(1, REVIEWS.length - per() + 1);
  const draw = () => {
    dots.innerHTML = Array.from({ length: pages() }, (_, j) => `<button aria-label="${j + 1}" class="${j === i ? "on" : ""}"></button>`).join("");
    $$("button", dots).forEach((b, j) => (b.onclick = () => go(j)));
  };
  const go = (n) => {
    const few = REVIEWS.length <= per();
    $(".revs").classList.toggle("few", few);
    i = Math.min(Math.max(n, 0), pages() - 1);
    const card = $(".rv", row);
    row.style.transform = `translateX(${i * (card.offsetWidth + 18)}px)`;
    draw();
  };
  $(".revs .prev").onclick = () => go(i - 1);
  $(".revs .next").onclick = () => go(i + 1);
  let x0 = null;
  row.addEventListener("touchstart", (e) => (x0 = e.touches[0].clientX), { passive: true });
  row.addEventListener("touchend", (e) => { if (x0 === null) return; const dx = e.changedTouches[0].clientX - x0; if (Math.abs(dx) > 40) go(i + (dx > 0 ? 1 : -1)); x0 = null; });
  addEventListener("resize", () => go(i));
  go(0);
})();

// ---------- date picker for the contact form (opens on click) ----------
const DAY = 864e5;
const iso = (t) => new Date(t).toISOString().slice(0, 10);
const parse = (d) => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10));
const heDate = (d) => d.split("-").reverse().join(".");
(() => {
  const dp = $(".dp"), root = $(".dp-box", dp), months = $(".cal-months", root), sum = $(".cal-sum", root);
  const ok = $(".dp-ok", root), clr = $(".cal-clear", root);
  const MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"];
  const now = new Date(), first = iso(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()));
  const last = iso(Date.UTC(now.getFullYear() + 1, now.getMonth(), now.getDate()));
  let y = +first.slice(0, 4), m = +first.slice(5, 7) - 1, cin = null, cout = null, lastFocus, closeT;
  const count = () => (innerWidth <= 700 ? 1 : 2);
  const monthHtml = (yy, mm) => {
    const start = Date.UTC(yy, mm, 1), days = new Date(Date.UTC(yy, mm + 1, 0)).getUTCDate(), pad = new Date(start).getUTCDay();
    let h = `<div class="cal-m"><h3>${MONTHS[mm]} ${yy}</h3><div class="cal-g"><b>א</b><b>ב</b><b>ג</b><b>ד</b><b>ה</b><b>ו</b><b>ש</b>${"<span></span>".repeat(pad)}`;
    for (let i = 0; i < days; i++) {
      const d = iso(start + i * DAY), cls = [], out = d < first || d > last;
      const canOut = cin && !cout && d > cin;
      if (out) cls.push("off");
      if (canOut) cls.push("can-out");
      if (d === cin) cls.push("cin"); if (d === cout) cls.push("cout");
      if (cin && cout && d > cin && d < cout) cls.push("mid");
      h += `<button type="button" data-d="${d}" class="${cls.join(" ")}" ${out ? "disabled" : ""} aria-label="${heDate(d)}" aria-pressed="${d === cin || d === cout}">${i + 1}${d === cin ? "<em>הגעה</em>" : d === cout ? "<em>עזיבה</em>" : ""}</button>`;
    }
    return h + "</div></div>";
  };
  const fill = () => {
    $("#cin").value = cin || ""; $("#cout").value = cout || "";
    $$(".date-field").forEach((b) => {
      const v = b.dataset.dp === "cin" ? cin : cout;
      $("span", b).textContent = v ? heDate(v) : "בחרו תאריך";
      b.classList.toggle("has", !!v);
    });
  };
  const draw = () => {
    let h = "", yy = y, mm = m;
    for (let k = 0; k < count(); k++) { h += monthHtml(yy, mm); mm++; if (mm > 11) { mm = 0; yy++; } }
    months.innerHTML = h;
    $(".cal-prev", root).disabled = `${y}-${String(m + 1).padStart(2, "0")}` <= first.slice(0, 7);
    $(".cal-next", root).disabled = `${yy}-${String(mm + 1).padStart(2, "0")}` > last.slice(0, 7);
    const n = cin && cout ? (parse(cout) - parse(cin)) / DAY : 0;
    sum.innerHTML = !cin ? "" : !cout ? `הגעה: <b>${heDate(cin)}</b> · בחרו תאריך עזיבה`
      : `הגעה: <b>${heDate(cin)}</b> · עזיבה: <b>${heDate(cout)}</b> · ${n === 1 ? "לילה אחד" : n + " לילות"}`;
    ok.hidden = !(cin && cout); clr.hidden = !cin;
    const stIn = $(".st-in", root), stOut = $(".st-out", root);
    stIn.className = "st-in " + (cin ? "done" : "now");
    stOut.className = "st-out " + (cout ? "done" : cin ? "now" : "");
    $("small", stIn).textContent = cin ? heDate(cin) : "בחרו יום";
    $("small", stOut).textContent = cout ? heDate(cout) : cin ? "עכשיו בחרו יום" : "בחרו יום";
    root.classList.toggle("picking-out", !!(cin && !cout));
  };
  const open = (which, from) => {
    lastFocus = from; clearTimeout(closeT);
    if (which === "cin" && cin && cout) { cin = null; cout = null; }   // start over from the arrival day
    if (which === "cout" && cin) cout = null;
    const at = (which === "cout" && cin) || cin || first;
    y = +at.slice(0, 4); m = +at.slice(5, 7) - 1;
    draw(); fill();
    dp.hidden = false; document.body.classList.add("no-scroll");
    requestAnimationFrame(() => dp.classList.add("open"));
    $(".dp-x", root).focus();
  };
  const close = () => {
    clearTimeout(closeT);
    if (cin && !cout) { cin = null; fill(); }   // an arrival day alone is not kept
    dp.classList.remove("open"); if ($(".bk").hidden) document.body.classList.remove("no-scroll");
    setTimeout(() => (dp.hidden = true), 250);
    lastFocus && lastFocus.focus();
  };
  $$(".date-field").forEach((b) => b.addEventListener("click", (e) => { e.preventDefault(); open(b.dataset.dp, b); }));
  // the label text above each field opens it too
  $$(".form .lbl").forEach((l) => l.addEventListener("click", (e) => { if (!e.target.closest(".date-field")) $(".date-field", l).click(); }));
  months.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-d]"); if (!b || b.disabled) return;
    const d = b.dataset.d;
    if (cin && !cout && d > cin) { cout = d; fill(); draw(); closeT = setTimeout(close, 900); }
    else { cin = d; cout = null; fill(); draw(); const st = $(".st-out", root); st.classList.remove("pulse"); void st.offsetWidth; st.classList.add("pulse"); }
  });
  months.addEventListener("mouseover", (e) => {
    const b = e.target.closest("button[data-d]");
    $$(".pv", months).forEach((x) => x.classList.remove("pv"));
    if (!b || !cin || cout || !b.classList.contains("can-out")) return;
    $$("button[data-d]", months).forEach((x) => { if (x.dataset.d > cin && x.dataset.d <= b.dataset.d) x.classList.add("pv"); });
  });
  months.addEventListener("mouseleave", () => $$(".pv", months).forEach((x) => x.classList.remove("pv")));
  const step = (k) => { m += k * count(); while (m > 11) { m -= 12; y++; } while (m < 0) { m += 12; y--; } draw(); };
  $(".cal-prev", root).onclick = () => step(-1);
  $(".cal-next", root).onclick = () => step(1);
  clr.onclick = () => { clearTimeout(closeT); cin = null; cout = null; fill(); draw(); };
  ok.onclick = close;
  $(".dp-x", root).onclick = close;
  dp.addEventListener("click", (e) => { if (e.target === dp) close(); });
  addEventListener("keydown", (e) => { if (e.key === "Escape" && !dp.hidden) close(); });
  let w = innerWidth; addEventListener("resize", () => { if ((w <= 700) !== (innerWidth <= 700)) { w = innerWidth; if (!dp.hidden) draw(); } });
})();

// ---------- "הזמינו עכשיו" opens the contact card ----------
(() => {
  const bk = $(".bk"), box = $(".bk-box", bk), inner = $("#contact .narrow"), home = inner.parentNode;
  let lastFocus = null;
  const open = (from) => {
    lastFocus = from;
    box.appendChild(inner);                       // the same form, moved in: dates and fields stay as filled
    bk.hidden = false; document.body.classList.add("no-scroll");
    requestAnimationFrame(() => bk.classList.add("open"));
    $(".bk-x", bk).focus();
  };
  const close = () => {
    if (bk.hidden) return;
    bk.classList.remove("open"); document.body.classList.remove("no-scroll");
    setTimeout(() => { bk.hidden = true; home.appendChild(inner); }, 250);
    lastFocus && lastFocus.focus();
  };
  $$("[data-book]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); open(a); }));
  $(".bk-x", bk).onclick = close;
  bk.addEventListener("click", (e) => { if (e.target === bk) close(); });
  addEventListener("keydown", (e) => { if (e.key === "Escape" && $(".dp").hidden) close(); });
})();

// ---------- contact form -> WhatsApp ----------
$(".form").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const fmt = (v) => (v ? v.split("-").reverse().join(".") : "");
  const lines = [`שלום, אשמח לבדוק זמינות ב${BIZ.name}`];
  if (f.get("name")) lines.push("שם: " + f.get("name"));
  if (f.get("cin")) lines.push(`תאריכים: ${fmt(f.get("cin"))}${f.get("cout") ? " עד " + fmt(f.get("cout")) : ""}`);
  if (f.get("guests")) lines.push("מספר אורחים: " + f.get("guests"));
  if (f.get("msg")) lines.push(f.get("msg"));
  open(waLink(lines.join("\n")), "_blank", "noopener");
});




// ---------- cookie notice ----------
(() => {
  const c = $(".cookie"), KEY = "mitzpe-kinneret-cookies";
  let saved = null; try { saved = localStorage.getItem(KEY); } catch (e) {}
  if (saved) return;
  document.body.classList.add("cookie-open");
  setTimeout(() => { c.hidden = false; requestAnimationFrame(() => c.classList.add("in")); }, 1200);
  const close = (v) => { try { localStorage.setItem(KEY, v); } catch (e) {} c.classList.remove("in"); document.body.classList.remove("cookie-open"); setTimeout(() => (c.hidden = true), 400); };
  $(".ok", c).onclick = () => close("yes");
  $(".no", c).onclick = () => close("no");
})();

// ---------- accessibility ----------
const a11y = $(".a11y");
$(".a11y-btn").onclick = () => { const o = a11y.classList.toggle("open"); $(".a11y-btn").setAttribute("aria-expanded", o); };
$$(".a11y [data-cls]").forEach((b) => (b.onclick = () => { const on = document.body.classList.toggle(b.dataset.cls); b.setAttribute("aria-pressed", on); }));

// ---------- reveal on scroll ----------
const io = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("vis"); io.unobserve(e.target); } }), { rootMargin: "0px 0px -8% 0px" });
$$(".rv-in").forEach((el) => io.observe(el));

// active link in drawer
const secs = $$("main section[id]");
const io2 = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) $$(".drawer a.l").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === "#" + e.target.id)); }), { rootMargin: "-45% 0px -50% 0px" });
secs.forEach((s) => io2.observe(s));
$("#year").textContent = new Date().getFullYear();
