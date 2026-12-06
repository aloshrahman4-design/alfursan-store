/* ═════════════════════════════════════════════════════════════════════════
   منتجات الأميرات — skincare store
   Products come from catalog/products.json, which the GitHub workflow
   (.github/workflows/skincare-sync.yml) fills from the Telegram channel.
   Store settings (name, WhatsApp, delivery fee…) live in catalog/config.json.
   Everything else — brand, skin type, concerns, ingredients, routine step — is
   worked out here from the post's text, so the channel needs no special format.
   ═════════════════════════════════════════════════════════════════════════ */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const AR_NUM = n => String(n).replace(/\d/g, d => "٠١٢٣٤٥٦٧٨٩"[d]);
const fmt = n => Number(n).toLocaleString("en-US") + " د.ع";
const norm = s => String(s || "").toLowerCase()
  .replace(/[ً-ْـ]/g, "").replace(/[أإآ]/g, "ا").replace(/ة/g, "ه").replace(/ى/g, "ي")
  .replace(/ؤ/g, "و").replace(/ئ/g, "ي").replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d))
  .replace(/[-_.'’]/g, " ").replace(/\s+/g, " ");
const has = (text, keys) => keys.some(k => text.includes(k));
const store = {
  get(k, d) { try { const v = localStorage.getItem("nada." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("nada." + k, JSON.stringify(v)); } catch {} },
};

/* ───────────────────────── knowledge base ───────────────────────── */

const BRANDS = [
  ["The Ordinary", "the ordinary|ذا اورديناري|اورديناري|ذي اورديناري"], ["CeraVe", "cerave|سيرافي|سيرا في"],
  ["La Roche-Posay", "la roche|laroche|لاروش|لا روش"], ["Bioderma", "bioderma|بيوديرما"], ["COSRX", "cosrx|كوسركس|كوزركس"],
  ["Vichy", "vichy|فيشي"], ["Avène", "avene|avène|افين|اڤين"], ["Eucerin", "eucerin|يوسرين"], ["Neutrogena", "neutrogena|نيتروجينا|نيوتروجينا"],
  ["Garnier", "garnier|غارنييه|كارنيه|غارنيه"], ["L'Oréal", "loreal|l oreal|l oréal|لوريال"], ["NIVEA", "nivea|نيفيا"], ["Cetaphil", "cetaphil|سيتافيل"],
  ["Simple", "simple|سمبل"], ["Some By Mi", "some by mi|somebymi|سوم باي مي"], ["Beauty of Joseon", "joseon|جوسون"],
  ["Isntree", "isntree|ايزنتري"], ["Anua", "anua|انوا"], ["SKIN1004", "skin1004|skin 1004|سكين 1004"], ["Round Lab", "round lab|roundlab|راوند لاب"],
  ["Torriden", "torriden|توريدن"], ["AXIS-Y", "axis y|axisy|اكسس واي"], ["Purito", "purito|بيوريتو"], ["Laneige", "laneige|لانيج"],
  ["Innisfree", "innisfree|انسفري|اينسفري"], ["Klairs", "klairs|كليرز"], ["Paula's Choice", "paula|باولا"], ["The INKEY List", "inkey|انكي"],
  ["Sesderma", "sesderma|سيسديرما"], ["SVR", "svr"], ["Uriage", "uriage|يورياج"], ["Filorga", "filorga|فيلورجا"], ["Mixa", "mixa|ميكسا"],
  ["Medicube", "medicube|ميديكيوب"], ["numbuzin", "numbuzin|نمبوزين"], ["Mary&May", "mary may|mary&may|ماري اند ماي"], ["Skin Aqua", "skin aqua|سكن اكوا"],
  ["Bioré", "biore|بيوري"], ["heimish", "heimish|هيميش"], ["BANILA CO", "banila|بانيلا"], ["MISSHA", "missha|ميشا"], ["Neogen", "neogen|نيوجين"],
  ["Dr.Jart+", "dr jart|drjart|دكتور جارت"], ["Clinique", "clinique|كلينيك"], ["Kiehl's", "kiehl|كيلز"], ["Olay", "olay|اولاي"],
  ["Bioaqua", "bioaqua|بيواكوا"], ["Dr.Rashel", "rashel|راشيل"], ["Celimax", "celimax|سيليماكس"], ["Haruharu", "haruharu|هاروهارو"],
  ["Dermalogica", "dermalogica|ديرمالوجيكا"], ["QV", "qv | qv|كيو في"], ["Kemei", "kemei"], ["Dove", "dove|دوف"],
  ["Vaseline", "vaseline|فازلين"], ["Palmer's", "palmer|بالمرز"], ["St. Ives", "st ives|سانت ايفز"], ["Himalaya", "himalaya|هيمالايا"],
  ["Johnson's", "johnson|جونسون"], ["Maybelline", "maybelline|ميبلين"], ["essence", "essence cosmetics"], ["SHEGLAM", "sheglam|شيكلام|شي جلام"],
  ["Huda Beauty", "huda beauty|هدى بيوتي"], ["Carmex", "carmex|كارمكس"], ["Hada Labo", "hada labo|هادا لابو"], ["Aveeno", "aveeno|افينو"], ["ACM", "acm laboratoire|ايه سي ام"], ["Ducray", "ducray|دوكري"], ["Isdin", "isdin|ايزدين"],
].map(([name, keys]) => ({ name, keys: keys.split("|").map(norm) }));

const CONCERNS = [
  { k: "acne", ar: "حبوب", t: "الحبوب والرؤوس السوداء", sub: "تنظيف عميق وتهدئة", c: "#F2B8A6", keys: "حبوب|حب الشباب|اكني|acne|blemish|رؤوس سوداء|الرؤوس|blackhead|بثور|ساليسيليك|salicylic|bha|تي تري|tea tree" },
  { k: "spots", ar: "تصبغات", t: "التصبغات والكلف", sub: "توحيد اللون وتفتيح البقع", c: "#E9C99A", keys: "تصبغ|بقع|نمش|كلف|تفتيح|توحيد|اثار|آثار|dark spot|pigment|whitening|brighten|arbutin|اربوتين|tranexamic|ترانيكساميك" },
  { k: "dull", ar: "نضارة", t: "البهتان وفقدان النضارة", sub: "إشراقة وجلو طبيعي", c: "#F4D49A", keys: "نضاره|اشراق|اشراقه|بهتان|باهته|glow|radian|vitamin c|فيتامين سي|فيتامين c|vit c|bright" },
  { k: "dry", ar: "جفاف", t: "الجفاف والتقشر", sub: "ترطيب عميق يدوم", c: "#B9D3E0", keys: "جفاف|ترطيب|مرطب|رطوبه|hydrat|moistur|hyaluronic|هيالورونيك|هيالرونيك|سيراميد|ceramide" },
  { k: "aging", ar: "تجاعيد", t: "التجاعيد والخطوط", sub: "شد ومرونة وتجديد", c: "#D6C1E4", keys: "تجاعيد|خطوط|شيخوخه|عمر|anti aging|anti age|wrinkle|retinol|ريتينول|رتينول|ببتيد|peptide|كولاجين|collagen|شد|firming" },
  { k: "pores", ar: "مسامات", t: "المسامات والدهون", sub: "تصغير المسامات وضبط اللمعان", c: "#C7DCC2", keys: "مسامات|دهون|لمعان|زيوت|pore|oil control|sebum|niacinamide|نياسيناميد|zinc|زنك|matte|مات" },
  { k: "sensitive", ar: "حساسية", t: "الاحمرار والتهيج", sub: "تهدئة وترميم الحاجز", c: "#F0C3C8", keys: "حساس|احمرار|تهيج|مهدي|مهدئ|calm|sooth|cica|centella|سيكا|سنتيلا|panthenol|بانثينول|ترميم|repair" },
  { k: "eyes", ar: "هالات", t: "الهالات والانتفاخ", sub: "عناية لطيفة لمحيط العين", c: "#C9C6E8", keys: "هالات|انتفاخ|محيط العين|حول العين|dark circle|eye cream|eye serum|puff" },
].map(c => ({ ...c, keys: c.keys.split("|").map(norm) }));

const SKINS = [
  { k: "oily", ar: "دهنية", d: "لمعان واضح ومسامات كبيرة", em: "💧", keys: ["دهني", "oily", "زيتيه"] },
  { k: "dry", ar: "جافة", d: "شد وتقشر خصوصاً بعد الغسل", em: "🌵", keys: ["جاف", "dry skin", "للبشره الجافه"] },
  { k: "combo", ar: "مختلطة", d: "لمعان بالجبهة والأنف بس", em: "🌗", keys: ["مختلط", "combination", "combo"] },
  { k: "sensitive", ar: "حساسة", d: "تحمر وتتهيج بسرعة", em: "🌸", keys: ["حساس", "sensitive"] },
  { k: "normal", ar: "عادية", d: "متوازنة وما تسبب مشاكل", em: "✨", keys: ["عاديه", "normal"] },
].map(s => ({ ...s, keys: s.keys.map(norm) }));
const ALL_SKIN_KEYS = ["جميع انواع", "كل انواع", "لجميع البشر", "لكل البشر", "all skin", "جميع البشرات"].map(norm);

const INGREDIENTS = [
  { k: "niacinamide", ar: "نياسيناميد", en: "Niacinamide", d: "يقلل الدهون ويصغّر مظهر المسامات ويوحّد لون البشرة. لطيف ويناسب أغلب الأنواع.", for: ["مسامات", "حبوب", "تصبغات"], keys: "niacinamide|نياسيناميد|نياسينامايد|vitamin b3|فيتامين b3|فيتامين بي 3" },
  { k: "hyaluronic", ar: "هيالورونيك أسيد", en: "Hyaluronic Acid", d: "يسحب الرطوبة ويحبسها داخل البشرة، فتصير ممتلئة وندية بدون ثقل.", for: ["جفاف", "كل الأنواع"], keys: "hyaluronic|هيالورونيك|هيالرونيك|هايلورونيك|هيالورونيك|ha serum" },
  { k: "vitc", ar: "فيتامين C", en: "Vitamin C", d: "مضاد أكسدة قوي يعطي إشراقة ويفتّح البقع ويحمي من أضرار الشمس. مكانه الصبح.", for: ["نضارة", "تصبغات"], keys: "vitamin c|vit c|فيتامين سي|فيتامين c|ascorbic|اسكوربيك" },
  { k: "retinol", ar: "ريتينول", en: "Retinol", d: "الأقوى ضد التجاعيد والحبوب، يسرّع تجديد الخلايا. بالليل فقط وابدئي تدريجياً.", for: ["تجاعيد", "حبوب"], keys: "retinol|ريتينول|رتينول|retinal|ريتينال|retinoid|bakuchiol|باكوتشيول" },
  { k: "bha", ar: "ساليسيليك أسيد", en: "Salicylic Acid · BHA", d: "يذوب بالدهون فيدخل المسامات وينظفها، ويقلل الحبوب والرؤوس السوداء.", for: ["حبوب", "مسامات"], keys: "salicylic|ساليسيليك|ساليسليك|bha" },
  { k: "aha", ar: "أحماض AHA", en: "Glycolic · Lactic", d: "تقشّر الطبقة الميتة بلطف فتصير البشرة أنعم وأكثر إشراقة. استخدميها بالليل.", for: ["نضارة", "تصبغات"], keys: "glycolic|جلايكوليك|جليكوليك|lactic|لاكتيك|aha|mandelic|ماندليك" },
  { k: "ceramide", ar: "سيراميد", en: "Ceramides", d: "دهون طبيعية ترمّم حاجز البشرة وتمنع فقدان الرطوبة. ممتاز للجافة والحساسة.", for: ["جفاف", "حساسية"], keys: "ceramide|سيراميد|سيرامايد" },
  { k: "centella", ar: "سنتيلا (سيكا)", en: "Centella · Cica", d: "عشبة مهدئة تخفف الاحمرار والتهيج وتسرّع شفاء آثار الحبوب.", for: ["حساسية", "حبوب"], keys: "centella|سنتيلا|cica|سيكا|madecassoside|ماديكاسوسايد" },
  { k: "snail", ar: "ميوسين الحلزون", en: "Snail Mucin", d: "يرطب ويرمم ويقلل آثار الحبوب ويعطي البشرة لمعة صحية.", for: ["جفاف", "آثار الحبوب"], keys: "snail|حلزون|mucin|ميوسين" },
  { k: "peptides", ar: "ببتيدات", en: "Peptides", d: "تحفز إنتاج الكولاجين فتشد البشرة وتقلل الخطوط الدقيقة.", for: ["تجاعيد"], keys: "peptide|ببتيد|collagen|كولاجين" },
  { k: "azelaic", ar: "أزيليك أسيد", en: "Azelaic Acid", d: "يعالج الحبوب والاحمرار والتصبغات بلطف — آمن حتى للحساسة.", for: ["حبوب", "حساسية", "تصبغات"], keys: "azelaic|ازيليك|ازيلك" },
  { k: "arbutin", ar: "ألفا أربوتين", en: "Alpha Arbutin", d: "يفتّح البقع الداكنة ويوحّد اللون تدريجياً بدون تهيج.", for: ["تصبغات"], keys: "arbutin|اربوتين" },
  { k: "tranexamic", ar: "ترانيكساميك", en: "Tranexamic Acid", d: "فعّال ضد الكلف والتصبغات العنيدة وآثار الحبوب الداكنة.", for: ["تصبغات"], keys: "tranexamic|ترانيكساميك|ترانكساميك|txa" },
  { k: "zinc", ar: "زنك", en: "Zinc PCA", d: "ينظم إفراز الدهون ويهدّي الحبوب الملتهبة.", for: ["حبوب", "مسامات"], keys: "zinc|زنك" },
  { k: "squalane", ar: "سكوالين", en: "Squalane", d: "زيت خفيف جداً يرطب بعمق بدون ما يسد المسامات.", for: ["جفاف"], keys: "squalane|سكوالين|سكوالان" },
  { k: "teatree", ar: "شجرة الشاي", en: "Tea Tree", d: "مضاد بكتيريا طبيعي يجفف الحبوب ويقلل الالتهاب.", for: ["حبوب"], keys: "tea tree|تي تري|شجره الشاي" },
  { k: "panthenol", ar: "بانثينول B5", en: "Panthenol", d: "يهدّي ويرطب ويقوي حاجز البشرة.", for: ["حساسية", "جفاف"], keys: "panthenol|بانثينول|b5" },
  { k: "rice", ar: "خلاصة الرز", en: "Rice Extract", d: "سر البشرة الكورية: تنعيم وتفتيح وإشراقة ناعمة.", for: ["نضارة"], keys: "rice|الرز|رز " },
].map(i => ({ ...i, keys: i.keys.split("|").map(norm) }));

const CAT_META = {
  "غسول": { ic: "c-cleanser", step: "تنظيف", use: ["بللي وجهج بماي فاتر", "دلكي كمية صغيرة بحركات دائرية ٣٠–٦٠ ثانية", "اشطفي ونشفي بلطف بالتربيت"] },
  "تونر": { ic: "c-toner", step: "موازنة", use: ["بعد الغسول على بشرة نظيفة", "وزعيه بكفوفج أو بقطنة وطبطبي لحد ما يتشرب"] },
  "سيروم": { ic: "c-serum", step: "علاج", use: ["٢–٣ قطرات على وجه نظيف بعد التونر", "طبطبي بلطف وانتظري دقيقة قبل المرطب"] },
  "مرطب": { ic: "c-cream", step: "ترطيب", use: ["كمية بحجم حبة البازلاء للوجه كله", "وزعيه للأعلى وللخارج، الصبح والمسا"] },
  "واقي شمس": { ic: "c-sun", step: "حماية", use: ["آخر خطوة بروتين الصبح", "كمية بطول إصبعين للوجه والرقبة", "جدديه كل ٢–٣ ساعات إذا كنتِ بالشمس"] },
  "ماسك": { ic: "c-mask", step: "عناية أسبوعية", use: ["١–٢ مرة بالأسبوع على وجه نظيف", "اتركيه حسب التعليمات ثم اشطفي أو ربتي الباقي"] },
  "مقشر": { ic: "c-scrub", step: "تقشير", use: ["١–٣ مرات بالأسبوع بالليل فقط", "لا تستخدميه بنفس ليلة الريتينول", "واقي الشمس ضروري باليوم الثاني"] },
  "عناية العيون": { ic: "c-eye", step: "محيط العين", use: ["كمية صغيرة جداً بإصبع البنصر", "طبطبي حول العين بدون فرك"] },
  "بكجات وعروض": { ic: "c-care", use: ["كل قطعة بالبكج تُستخدم حسب طريقتها — اسألينا على واتساب إذا محتارة"] },
  "الشفاه": { ic: "c-lip", use: ["على شفايف نظيفة وجافة، وجدديه وقت ما تحتاجين"] },
  "الجسم": { ic: "c-body", use: ["على بشرة رطبة بعد الشاور لأفضل امتصاص"] },
  "الشعر": { ic: "c-hair", use: ["حسب التعليمات المكتوبة على العبوة"] },
  "مكياج": { ic: "c-makeup", use: ["على بشرة مرطبة ومحمية بواقي الشمس"] },
  "عطور": { ic: "c-perfume", use: ["رشيه على نقاط النبض: الرسغ والرقبة"] },
};
const catMeta = c => CAT_META[c] || { ic: "c-care", use: ["اتبعي التعليمات المكتوبة على العبوة"] };

const ROUTINES = {
  am: { full: ["غسول", "تونر", "سيروم", "عناية العيون", "مرطب", "واقي شمس"], simple: ["غسول", "مرطب", "واقي شمس"] },
  pm: { full: ["غسول", "مقشر", "تونر", "سيروم", "عناية العيون", "مرطب"], simple: ["غسول", "سيروم", "مرطب"] },
};
const CORE_STEPS = ["غسول", "سيروم", "مرطب", "واقي شمس"];

const GOVS = ["بغداد", "البصرة", "نينوى", "أربيل", "النجف", "كربلاء", "ذي قار", "بابل", "الأنبار", "ديالى", "كركوك", "صلاح الدين", "واسط", "ميسان", "القادسية", "المثنى", "دهوك", "السليمانية", "حلبجة"];

/* ───────────────────────── state ───────────────────────── */

let STORE = {
  name: "منتجات الأميرات", nameLatin: "AMEERAT", tagline: "عناية أصلية بالبشرة · توصيل لكل العراق",
  whatsapp: "", telegram: "", instagram: "", deliveryFee: 5000, freeShippingFrom: 50000, newDays: 4,
};
let CAT_ORDER = [];
let PRODUCTS = [];
let BY_ID = new Map();
const F = { cat: "الكل", concern: null, skins: new Set(), brands: new Set(), ingr: null, max: 0, q: "", sort: "new" };
let PAGE = 24;
let shown = PAGE;
let CART = store.get("cart", {});
let WISH = store.get("wish", []);
let RECENT = store.get("recent", []);
let PROFILE = store.get("profile", null);
let TOD = new Date().getHours() >= 17 || new Date().getHours() < 4 ? "pm" : "am";

/* ───────────────────────── boot ───────────────────────── */

boot();

async function boot() {
  renderSkeleton();
  bindUI();
  const [cfg, list] = await Promise.allSettled([
    fetch("catalog/config.json", { cache: "no-store" }).then(r => r.json()),
    fetch("catalog/products.json?v=" + Math.floor(Date.now() / 60000), { cache: "no-store" }).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); }),
  ]);
  if (cfg.status === "fulfilled") {
    Object.assign(STORE, cfg.value.store || {});
    CAT_ORDER = (cfg.value.categories || []).map(c => c[0]);
    if (!STORE.telegram) {
      const ch = (cfg.value.channels || [])[0];
      STORE.telegram = ch ? (typeof ch === "string" ? ch : ch.channel || "") : "";
    }
  }
  applyStore();
  if (list.status === "rejected") { PRODUCTS = []; renderAll(true); return; }
  PRODUCTS = list.value.map(enrich).filter(Boolean);
  PRODUCTS.forEach(p => BY_ID.set(p.id, p));
  // forget cart/wish entries for products that are gone from the channel
  for (const id of Object.keys(CART)) if (!BY_ID.has(id)) delete CART[id];
  WISH = WISH.filter(id => BY_ID.has(id));
  RECENT = RECENT.filter(id => BY_ID.has(id));
  saveAll();
  renderAll();
  routeFromHash();
}

function enrich(raw) {
  if (!raw || !raw.id) return null;
  // channel posts decorate names with emojis (💕 … 💕): keep them out of the product name
  const name = String(raw.name || "").replace(/^[\p{Extended_Pictographic}\uFE0F\u200D\s]+|[\p{Extended_Pictographic}\uFE0F\u200D\s]+$/gu, "").trim() || "منتج جديد";
  const description = String(raw.description || "").trim();
  const text = norm(name + " " + description);
  const brand = BRANDS.find(b => has(text, b.keys));
  const concerns = CONCERNS.filter(c => has(text, c.keys)).map(c => c.ar);
  let skins = SKINS.filter(s => has(text, s.keys)).map(s => s.ar);
  const allSkins = has(text, ALL_SKIN_KEYS);
  const ingredients = INGREDIENTS.filter(i => has(text, i.keys)).map(i => i.k);
  const vol = (name + " " + description).replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d)).match(/(\d{1,4})\s*(ml|مل|ملي|مللي|g|gm|غم|غرام|جرام)\b/i);
  const created = new Date(raw.createdAt).getTime() || 0;
  return {
    id: String(raw.id), name, description, price: Number(raw.price) || 0,
    category: raw.category || "عناية", images: (raw.images || []).filter(Boolean),
    link: raw.link || "", created, brand: brand ? brand.name : "", concerns, skins, allSkins, ingredients,
    volume: vol ? `${vol[1]} ${/g|غ|ج/i.test(vol[2]) ? "غم" : "مل"}` : "",
    isNew: created && Date.now() - created < (STORE.newDays || 4) * 864e5,
    search: text,
  };
}

function applyStore() {
  document.title = `${STORE.name} | عناية أصلية بالبشرة`;
  $$('[data-store]').forEach(el => { const v = STORE[el.dataset.store]; if (v) el.textContent = v; });
  const ann = [
    "منتجات أصلية 100%", "الدفع عند الاستلام", "توصيل لكل محافظات العراق",
    STORE.freeShippingFrom > 0 ? `توصيل مجاني للطلبات فوق ${fmt(STORE.freeShippingFrom)}` : "توصيل سريع",
    "اختبار بشرة مجاني وروتين مخصص لج", "استشارة مجانية على واتساب",
  ];
  $("#announce").innerHTML = [...ann, ...ann].map(t => `<span>${esc(t)}</span>`).join("");
  $("#trustShip").textContent = STORE.freeShippingFrom > 0 ? `مجاناً للطلبات فوق ${fmt(STORE.freeShippingFrom)}` : "توصيل سريع لكل المحافظات";
  const soc = [];
  if (STORE.whatsapp) soc.push(`<a href="https://wa.me/${esc(STORE.whatsapp)}" target="_blank" rel="noopener" aria-label="واتساب"><svg class="i"><use href="#i-wa"/></svg></a>`);
  if (STORE.telegram) soc.push(`<a href="https://t.me/${esc(STORE.telegram)}" target="_blank" rel="noopener" aria-label="تليجرام"><svg class="i"><use href="#i-tg"/></svg></a>`);
  if (STORE.instagram) soc.push(`<a href="https://instagram.com/${esc(STORE.instagram)}" target="_blank" rel="noopener" aria-label="انستغرام"><svg class="i"><use href="#i-ig"/></svg></a>`);
  $("#socials").innerHTML = soc.join("");
  $("#footWa").href = STORE.whatsapp ? `https://wa.me/${STORE.whatsapp}?text=${encodeURIComponent("مرحبا، أحتاج استشارة بخصوص بشرتي 🌸")}` : "#";
  $("#footWa").target = "_blank";
}

/* ───────────────────────── rendering ───────────────────────── */

function categories() {
  const counts = {};
  PRODUCTS.forEach(p => counts[p.category] = (counts[p.category] || 0) + 1);
  const cats = Object.keys(counts).sort((a, b) => {
    const ia = CAT_ORDER.indexOf(a), ib = CAT_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || counts[b] - counts[a];
  });
  return { cats, counts };
}

function renderAll(failed) {
  const { cats, counts } = categories();
  // hero stats
  const brands = new Set(PRODUCTS.map(p => p.brand).filter(Boolean));
  countUp($("#statCount"), PRODUCTS.length);
  countUp($("#statNew"), PRODUCTS.filter(p => Date.now() - p.created < 7 * 864e5).length);
  countUp($("#statBrands"), brands.size);
  // categories rail
  $("#catRail").innerHTML = ["الكل", ...cats].map(c => `
    <button class="cat-pill ${F.cat === c ? "active" : ""}" data-cat="${esc(c)}" role="tab">
      <span class="ring"><svg class="i"><use href="#${c === "الكل" ? "c-all" : catMeta(c).ic}"/></svg></span>
      ${esc(c)}<small>${AR_NUM(c === "الكل" ? PRODUCTS.length : counts[c])} منتج</small>
    </button>`).join("");
  $("#catChips").innerHTML = ["الكل", ...cats].map(c => `<button class="chip ${F.cat === c ? "active" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`).join("");
  $("#footCats").innerHTML = cats.slice(0, 6).map(c => `<a href="#shop" data-cat="${esc(c)}">${esc(c)}</a>`).join("") || `<a href="#shop">كل المنتجات</a>`;
  // concerns
  $("#concerns").innerHTML = CONCERNS.map(c => {
    const n = PRODUCTS.filter(p => p.concerns.includes(c.ar)).length;
    return `<button class="concern" style="--c:${c.c}" data-concern="${esc(c.ar)}">
      <span class="n">${n ? AR_NUM(n) + " منتج" : ""}</span>
      <div><h3>${esc(c.t)}</h3><p>${esc(c.sub)}</p></div>
      <span class="go"><svg class="i"><use href="#i-arrow"/></svg></span></button>`;
  }).join("");
  renderIngredients();
  renderProfileChip();
  renderGrid(failed);
  renderRoutine();
  renderRecent();
  renderCounts();
}

function countUp(el, to) {
  const start = performance.now(), dur = 1100;
  const tick = t => { const k = Math.min(1, (t - start) / dur); el.textContent = AR_NUM(Math.round(to * (1 - Math.pow(1 - k, 3)))); if (k < 1) requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}

function renderSkeleton() {
  $("#grid").innerHTML = Array.from({ length: 8 }, () => `<div class="skel"><div class="s1"></div><div class="s2"></div><div class="s3"></div><div class="s4"></div></div>`).join("");
}

function filtered() {
  const tokens = norm(F.q).split(" ").filter(Boolean);
  let list = PRODUCTS.filter(p =>
    (F.cat === "الكل" || p.category === F.cat) &&
    (!F.concern || p.concerns.includes(F.concern)) &&
    (!F.skins.size || p.allSkins || !p.skins.length || p.skins.some(s => F.skins.has(s))) &&
    (!F.brands.size || F.brands.has(p.brand)) &&
    (!F.ingr || p.ingredients.includes(F.ingr)) &&
    (!F.max || !p.price || p.price <= F.max) &&
    tokens.every(t => p.search.includes(t) || norm(p.category).includes(t) || p.ingredients.some(k => INGREDIENTS.find(i => i.k === k).keys.some(x => x.includes(t)))));
  const byNew = (a, b) => b.created - a.created;
  if (F.sort === "low") list.sort((a, b) => (a.price || 1e12) - (b.price || 1e12));
  else if (F.sort === "high") list.sort((a, b) => b.price - a.price);
  else if (F.sort === "match" && PROFILE) list.sort((a, b) => score(b, null) - score(a, null) || byNew(a, b));
  else list.sort(byNew);
  return list;
}

function renderGrid(failed) {
  const list = filtered();
  const grid = $("#grid");
  const nFilters = (F.concern ? 1 : 0) + F.skins.size + F.brands.size + (F.ingr ? 1 : 0) + (F.max ? 1 : 0);
  setCount("filters", nFilters);
  // active filter pills
  const pills = [];
  if (F.q) pills.push(["q", `بحث: ${F.q}`]);
  if (F.concern) pills.push(["concern", F.concern]);
  F.skins.forEach(s => pills.push(["skin:" + s, "بشرة " + s]));
  F.brands.forEach(b => pills.push(["brand:" + b, b]));
  if (F.ingr) pills.push(["ingr", INGREDIENTS.find(i => i.k === F.ingr).ar]);
  if (F.max) pills.push(["max", `حتى ${fmt(F.max)}`]);
  $("#activeFilters").innerHTML = pills.map(([k, t]) => `<button class="chip" data-unfilter="${esc(k)}">${esc(t)} <span class="x">×</span></button>`).join("");
  $("#resultLine").textContent = PRODUCTS.length ? `${AR_NUM(list.length)} منتج${F.cat !== "الكل" ? " في " + F.cat : ""}` : "";
  if (!PRODUCTS.length) {
    grid.innerHTML = `<div class="empty"><div class="art"><svg class="i"><use href="#c-serum"/></svg></div>
      <h3>${failed ? "ما گدرنا نحمّل المنتجات" : "المنتجات في الطريق ✨"}</h3>
      <p>${failed ? "تأكدي من الإنترنت وجربي مرة ثانية." : "أول ما تنزل منتجات جديدة بالقناة تظهر هنا تلقائياً."}</p>
      ${failed ? `<button class="btn btn-primary" onclick="location.reload()">إعادة المحاولة</button>` : (STORE.telegram ? `<a class="btn btn-primary" href="https://t.me/${esc(STORE.telegram)}" target="_blank" rel="noopener"><svg class="i"><use href="#i-tg"/></svg> تابعي القناة</a>` : "")}</div>`;
    $("#moreWrap").hidden = true;
    return;
  }
  if (!list.length) {
    grid.innerHTML = `<div class="empty"><div class="art"><svg class="i"><use href="#i-search"/></svg></div>
      <h3>ما لگينا نتائج</h3><p>جربي كلمة ثانية أو امسحي الفلاتر.</p>
      <button class="btn btn-primary" data-reset>مسح كل الفلاتر</button></div>`;
    $("#moreWrap").hidden = true;
    return;
  }
  grid.innerHTML = list.slice(0, shown).map((p, i) => cardHTML(p, i)).join("");
  $("#moreWrap").hidden = list.length <= shown;
  $("#moreBtn").textContent = `عرض المزيد (${AR_NUM(list.length - shown)})`;
}

function imgOr(p, cls = "", alt = "") {
  return p.images[0]
    ? `<img src="${esc(p.images[0])}" alt="${esc(alt || p.name)}" loading="lazy" decoding="async" class="${cls}">`
    : `<span class="ph ${cls}" style="display:grid;place-items:center"><svg class="i" style="width:40%;height:40%;stroke-width:1.2;color:var(--muted)"><use href="#${catMeta(p.category).ic}"/></svg></span>`;
}

function matches(p) {
  if (!PROFILE) return false;
  const skinOk = p.allSkins || p.skins.includes(PROFILE.skin);
  const concernOk = p.concerns.some(c => PROFILE.concerns.includes(c));
  return concernOk && (skinOk || !p.skins.length);
}

function cardHTML(p, i) {
  const inWish = WISH.includes(p.id);
  const badges = [];
  if (p.isNew) badges.push(`<span class="badge new">جديد</span>`);
  if (matches(p)) badges.push(`<span class="badge match">✓ يناسب بشرتج</span>`);
  return `<article class="card" data-id="${esc(p.id)}" style="animation-delay:${Math.min(i % PAGE, 12) * 40}ms" tabindex="0">
    <div class="card-media">
      ${p.images[0] ? `<img class="main" src="${esc(p.images[0])}" alt="${esc(p.name)}" loading="lazy" decoding="async">` : `<div class="noimg"><svg class="i"><use href="#${catMeta(p.category).ic}"/></svg></div>`}
      ${p.images[1] ? `<img class="alt" src="${esc(p.images[1])}" alt="" loading="lazy" decoding="async">` : ""}
      <div class="badges">${badges.join("")}</div>
      <button class="heart ${inWish ? "on" : ""}" data-wish="${esc(p.id)}" aria-label="أضيفي للمفضلة" aria-pressed="${inWish}"><svg class="i"><use href="#i-heart"/></svg></button>
      <button class="quick-add ${CART[p.id] ? "done" : ""}" data-add="${esc(p.id)}" aria-label="أضيفي للسلة"><svg class="i"><use href="#${CART[p.id] ? "i-check" : "i-plus"}"/></svg></button>
    </div>
    <div class="card-body">
      ${p.brand ? `<span class="brand-l">${esc(p.brand)}</span>` : ""}
      <h3 class="card-name">${esc(p.name)}</h3>
      <div class="card-meta"><span>${esc(p.category)}</span>${p.volume ? `<i class="sep"></i><span>${esc(p.volume)}</span>` : ""}</div>
      <div class="card-price">${p.price ? `<span class="price">${Number(p.price).toLocaleString("en-US")} <small>د.ع</small></span>` : `<span class="price ask">السعر عند الطلب</span>`}</div>
    </div>
  </article>`;
}

function renderIngredients() {
  $("#ingrRail").innerHTML = INGREDIENTS.map(i => {
    const n = PRODUCTS.filter(p => p.ingredients.includes(i.k)).length;
    return `<button class="ingr" data-ingr="${i.k}">
      <svg class="mol"><use href="#mol"/></svg>
      <span class="en">${esc(i.en)}</span><h3>${esc(i.ar)}</h3><p>${esc(i.d)}</p>
      <div class="for">${i.for.map(f => `<span class="tag sage">${esc(f)}</span>`).join("")}</div>
      <span class="cnt">${n ? `${AR_NUM(n)} منتج يحتويه ←` : "قريباً"}</span></button>`;
  }).join("");
}

function renderRecent() {
  const items = RECENT.map(id => BY_ID.get(id)).filter(Boolean).slice(0, 10);
  $("#recentWrap").innerHTML = items.length < 2 ? "" : `<div class="recent-label"><svg class="i" style="width:16px"><use href="#i-spark"/></svg> شاهدتِ مؤخراً</div>
    <div class="recent">${items.map(p => `<button class="recent-item" data-open-p="${esc(p.id)}">${imgOr(p)}<span>${esc(p.name)}</span></button>`).join("")}</div>`;
}

function renderProfileChip() {
  if (PROFILE) {
    $("#profileChip").innerHTML = `<span class="profile-chip">✓ بشرتج: <b>${esc(PROFILE.skin)}</b>${PROFILE.concerns.length ? " · تركيز: " + esc(PROFILE.concerns.join("، ")) : ""}</span>`;
    $("#quizCta").textContent = "شوفي روتينج أو أعيدي الاختبار";
    $("#routineTitle").textContent = `روتينج المخصص لبشرة ${PROFILE.skin}`;
  } else {
    $("#profileChip").innerHTML = "";
  }
}

/* ───────── scoring: how well a product fits a profile / routine slot ───────── */

function score(p, tod, profile = PROFILE) {
  let s = 0;
  if (p.images.length) s += 1;
  if (p.price) s += .5;
  s += Math.max(0, 1 - (Date.now() - p.created) / (60 * 864e5)) * .5; // newer is a bit better
  if (profile) {
    s += 3 * p.concerns.filter(c => profile.concerns.includes(c)).length;
    if (p.skins.includes(profile.skin)) s += 2.5; else if (p.allSkins || !p.skins.length) s += .6; else s -= 1.5;
    if (profile.skin === "حساسة" && (p.ingredients.includes("retinol") || p.ingredients.includes("aha"))) s -= 2;
    if (profile.skin === "حساسة" && (p.ingredients.includes("centella") || p.ingredients.includes("ceramide"))) s += 1.5;
    if (profile.budget && p.price > profile.budget) s -= 4;
  }
  if (tod === "am") { if (p.ingredients.includes("retinol") || p.ingredients.includes("aha")) s -= 6; if (p.ingredients.includes("vitc")) s += 1.5; }
  if (tod === "pm" && p.ingredients.includes("vitc")) s -= 1;
  if (tod === "pm" && profile && profile.concerns.includes("تجاعيد") && p.ingredients.includes("retinol")) s += 2;
  return s;
}

function pick(cat, tod, profile = PROFILE, exclude = new Set()) {
  let best = null, bs = -1e9;
  for (const p of PRODUCTS) {
    if (p.category !== cat || exclude.has(p.id)) continue;
    const s = score(p, tod, profile);
    if (s > bs) { bs = s; best = p; }
  }
  return best;
}

function routineFor(tod, profile = PROFILE) {
  const level = profile && profile.level === "simple" ? "simple" : "full";
  const used = new Set();
  return ROUTINES[tod][level].map(cat => {
    const p = pick(cat, tod, profile, used);
    if (p) used.add(p.id);
    return { cat, p };
  }).filter(s => s.p || CORE_STEPS.includes(s.cat));
}

function whyText(cat, p) {
  if (!p) return "قريباً بالمتجر";
  const bits = [];
  if (PROFILE) {
    const c = p.concerns.filter(x => PROFILE.concerns.includes(x));
    if (c.length) bits.push("يعالج " + c.join(" و"));
    if (p.skins.includes(PROFILE.skin)) bits.push("مخصص للبشرة " + PROFILE.skin);
  }
  if (!bits.length && p.ingredients.length) bits.push("فيه " + INGREDIENTS.find(i => i.k === p.ingredients[0]).ar);
  return bits.join(" · ") || (catMeta(cat).step ? "خطوة " + catMeta(cat).step : "");
}

function renderRoutine() {
  $("#routine").dataset.tod = TOD;
  $$(".tod-switch button").forEach(b => b.classList.toggle("on", b.dataset.tod === TOD));
  const steps = routineFor(TOD);
  $("#steps").innerHTML = steps.map((s, i) => `
    <div class="step" ${s.p ? `data-open-p="${esc(s.p.id)}"` : `data-cat-jump="${esc(s.cat)}"`} style="animation-delay:${i * 70}ms">
      <div class="step-n"><b>${AR_NUM(i + 1)}</b> ${esc(catMeta(s.cat).step || "")}</div>
      <h4>${esc(s.cat)}</h4>
      <div class="pick">${s.p ? imgOr(s.p) : `<span class="ph"><svg class="i"><use href="#${catMeta(s.cat).ic}"/></svg></span>`}<span>${s.p ? esc(s.p.name) : "ما متوفر حالياً"}</span></div>
      <div class="why">${esc(whyText(s.cat, s.p))}</div>
    </div>`).join("");
  const ps = steps.map(s => s.p).filter(Boolean);
  const total = ps.reduce((a, p) => a + p.price, 0);
  $("#routineSum").innerHTML = ps.length ? `${AR_NUM(ps.length)} منتجات · المجموع <b>${fmt(total)}</b>` : "";
  $("#addRoutine").disabled = !ps.length;
  $("#routineSub").textContent = TOD === "am"
    ? "الصبح: نظفي، رطبي، واحمي — واقي الشمس هو أهم خطوة ضد التصبغات والتجاعيد"
    : "المسا: وقت العلاج والترميم — البشرة تتجدد وأنتِ نايمة";
}

/* ───────────────────────── cart & wishlist ───────────────────────── */

function saveAll() { store.set("cart", CART); store.set("wish", WISH); store.set("recent", RECENT); }

function setCount(key, n) {
  $$(`[data-count="${key}"]`).forEach(b => {
    const was = b.textContent;
    b.textContent = AR_NUM(n);
    b.classList.toggle("on", n > 0);
    if (was !== b.textContent && n > 0) { b.classList.remove("pop"); void b.offsetWidth; b.classList.add("pop"); }
  });
}

function renderCounts() {
  setCount("cart", Object.values(CART).reduce((a, b) => a + b, 0));
  setCount("wish", WISH.length);
}

function addToCart(id, qty = 1, fromEl) {
  const p = BY_ID.get(id); if (!p) return;
  CART[id] = (CART[id] || 0) + qty;
  saveAll(); renderCounts();
  if (fromEl) fly(fromEl);
  $$(`[data-add="${CSS.escape(id)}"]`).forEach(b => { b.classList.add("done"); b.innerHTML = `<svg class="i"><use href="#i-check"/></svg>`; });
  toast(`<span>${p.images[0] ? `<img src="${esc(p.images[0])}" alt="">` : ""}</span>انضافت للسلة <button data-open="cart">عرض السلة</button>`);
  if (navigator.vibrate) navigator.vibrate(12);
  if ($("#cart").classList.contains("on")) renderCart();
}

function toggleWish(id) {
  const on = !WISH.includes(id);
  WISH = on ? [id, ...WISH] : WISH.filter(x => x !== id);
  saveAll(); renderCounts();
  $$(`[data-wish="${CSS.escape(id)}"]`).forEach(b => { b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  toast(on ? "انضافت للمفضلة ♡" : "انشالت من المفضلة");
  if ($("#wish").classList.contains("on")) renderWish();
}

function fly(fromEl) {
  const target = window.innerWidth <= 720 ? $('.bnav [data-open="cart"]') : $("#cartBtn");
  if (!target || !fromEl.getBoundingClientRect) return;
  const a = fromEl.getBoundingClientRect(), b = target.getBoundingClientRect();
  const dot = document.createElement("div");
  dot.className = "fly";
  document.body.appendChild(dot);
  const x0 = a.left + a.width / 2 - 11, y0 = a.top + a.height / 2 - 11, x1 = b.left + b.width / 2 - 11, y1 = b.top + b.height / 2 - 11;
  dot.animate([
    { transform: `translate(${x0}px,${y0}px) scale(1)`, opacity: 1 },
    { transform: `translate(${(x0 + x1) / 2}px,${Math.min(y0, y1) - 80}px) scale(1.2)`, opacity: 1, offset: .5 },
    { transform: `translate(${x1}px,${y1}px) scale(.3)`, opacity: .4 },
  ], { duration: 700, easing: "cubic-bezier(.5,0,.5,1)" }).onfinish = () => dot.remove();
  dot.style.left = dot.style.top = "0";
}

function cartTotals() {
  let sub = 0, n = 0, unpriced = 0;
  for (const [id, q] of Object.entries(CART)) { const p = BY_ID.get(id); if (!p) continue; n += q; if (p.price) sub += p.price * q; else unpriced++; }
  const free = STORE.freeShippingFrom > 0 && sub >= STORE.freeShippingFrom;
  const ship = n ? (free ? 0 : Number(STORE.deliveryFee) || 0) : 0;
  return { sub, n, ship, free, total: sub + ship, unpriced };
}

let checkoutStep = false;

function renderCart() {
  const ids = Object.keys(CART).filter(id => BY_ID.has(id));
  const t = cartTotals();
  $("#cartN").textContent = t.n ? `(${AR_NUM(t.n)} قطعة)` : "";
  if (!ids.length) {
    checkoutStep = false;
    $("#cartBody").innerHTML = `<div class="d-empty"><svg class="i"><use href="#i-bag"/></svg><h3>سلتج فارغة</h3><p>اكتشفي منتجات تناسب بشرتج</p>
      <div class="cta-row" style="justify-content:center"><button class="btn btn-primary" data-go-shop>تسوّقي الآن</button><button class="btn btn-ghost" data-open-quiz>اختبار البشرة</button></div></div>`;
    $("#cartFoot").innerHTML = "";
    $("#cartFoot").hidden = true;
    return;
  }
  $("#cartFoot").hidden = false;
  if (checkoutStep) return renderCheckout(t);
  const shipLine = STORE.freeShippingFrom > 0
    ? (t.free ? `<div class="ship-bar done">🎉 مبروك! طلبج صار <b>توصيل مجاني</b><div class="track"><div class="fill" style="width:100%"></div></div></div>`
      : `<div class="ship-bar">باقي <b>${fmt(STORE.freeShippingFrom - t.sub)}</b> وتحصلين على توصيل مجاني<div class="track"><div class="fill" style="width:${Math.min(100, t.sub / STORE.freeShippingFrom * 100)}%"></div></div></div>`)
    : "";
  // "complete your routine": core steps missing from the cart
  const inCart = new Set(ids.map(id => BY_ID.get(id).category));
  const missing = CORE_STEPS.filter(c => !inCart.has(c)).map(c => pick(c, null)).filter(Boolean).slice(0, 4);
  const ups = missing.length ? `<div class="upsell"><b>كمّلي روتينج:</b> ناقصج ${missing.map(p => p.category).join("، ")}
    <div class="ups">${missing.map(p => `<button data-open-p="${esc(p.id)}">${imgOr(p)}<span>${esc(p.name)}</span></button>`).join("")}</div></div>` : "";
  $("#cartBody").innerHTML = shipLine + ids.map(id => {
    const p = BY_ID.get(id), q = CART[id];
    return `<div class="ci">${imgOr(p)}
      <div class="ci-info">
        <div style="display:flex;justify-content:space-between;gap:8px"><span class="ci-name" data-open-p="${esc(id)}" style="cursor:pointer">${esc(p.name)}</span><button class="ci-del" data-del="${esc(id)}" aria-label="حذف"><svg class="i" style="width:16px"><use href="#i-x"/></svg></button></div>
        ${p.brand ? `<span class="brand-l" style="text-align:right">${esc(p.brand)}</span>` : ""}
        <div class="ci-row"><div class="qty"><button data-q="${esc(id)}" data-d="1" aria-label="زيادة">+</button><span>${AR_NUM(q)}</span><button data-q="${esc(id)}" data-d="-1" aria-label="نقصان">−</button></div>
        <b style="font-size:.9rem">${p.price ? fmt(p.price * q) : "السعر عند الطلب"}</b></div>
      </div></div>`;
  }).join("") + ups;
  $("#cartFoot").innerHTML = `
    <div class="lines">
      <div><span>المجموع</span><span>${fmt(t.sub)}</span></div>
      <div><span>التوصيل</span><span>${t.ship ? fmt(t.ship) : "مجاني"}</span></div>
      <div class="tot"><span>الإجمالي</span><span>${fmt(t.total)}</span></div>
    </div>
    ${t.unpriced ? `<div class="note">ℹ️ بعض المنتجات سعرها يتأكد وياج على واتساب.</div>` : ""}
    <button class="btn btn-primary btn-block" id="toCheckout">متابعة الطلب <svg class="i"><use href="#i-arrow"/></svg></button>`;
}

function renderCheckout(t) {
  const c = store.get("customer", {});
  $("#cartBody").innerHTML = `
    <button class="back-link" id="backToCart"><svg class="i" style="width:16px"><use href="#i-back"/></svg> رجوع للسلة</button>
    <h3 style="font-size:1.2rem">معلومات التوصيل</h3>
    <form class="form" id="orderForm" novalidate>
      <div class="field"><label for="f-name">الاسم</label><input id="f-name" name="name" autocomplete="name" value="${esc(c.name || "")}" required><div class="msg">اكتبي اسمج</div></div>
      <div class="field"><label for="f-phone">رقم الهاتف</label><input id="f-phone" name="phone" type="tel" inputmode="tel" dir="ltr" style="text-align:right" placeholder="07XX XXX XXXX" autocomplete="tel" value="${esc(c.phone || "")}" required><div class="msg">رقم عراقي صحيح يبدأ بـ 07 (11 رقم)</div></div>
      <div class="field"><label for="f-gov">المحافظة</label><select id="f-gov" name="gov" required><option value="">اختاري المحافظة</option>${GOVS.map(g => `<option ${c.gov === g ? "selected" : ""}>${g}</option>`).join("")}</select><div class="msg">اختاري المحافظة</div></div>
      <div class="field"><label for="f-addr">العنوان بالتفصيل</label><input id="f-addr" name="addr" placeholder="المنطقة، أقرب نقطة دالة" value="${esc(c.addr || "")}" required><div class="msg">اكتبي العنوان</div></div>
      <div class="field"><label for="f-note">ملاحظات (اختياري)</label><textarea id="f-note" name="note" placeholder="مثلاً: نوع بشرتي، وقت التوصيل المناسب…"></textarea></div>
      <div class="note"><svg class="i" style="width:18px;color:var(--ok)"><use href="#i-shield"/></svg> الدفع عند الاستلام — تفحصين الطلب قبل ما تدفعين.</div>
    </form>`;
  $("#cartFoot").innerHTML = `
    <div class="lines"><div class="tot" style="border:0;margin:0;padding:0"><span>الإجمالي</span><span>${fmt(t.total)}</span></div></div>
    <button class="btn btn-wa btn-block" id="sendOrder"><svg class="i"><use href="#i-wa"/></svg> إرسال الطلب على واتساب</button>`;
}

function sendOrder() {
  const f = $("#orderForm"); if (!f) return;
  const v = Object.fromEntries(new FormData(f));
  const phone = String(v.phone || "").replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d)).replace(/[\s-]/g, "");
  const ok = {
    name: String(v.name || "").trim().length >= 2,
    phone: /^(07\d{9}|\+?9647\d{9}|009647\d{9})$/.test(phone),
    gov: !!v.gov, addr: String(v.addr || "").trim().length >= 3,
  };
  let first = null;
  for (const [k, good] of Object.entries(ok)) {
    const field = f.elements[k].closest(".field");
    field.classList.toggle("err", !good);
    if (!good && !first) first = f.elements[k];
  }
  if (first) { first.focus(); return; }
  store.set("customer", { name: v.name.trim(), phone, gov: v.gov, addr: v.addr.trim() });
  if (!STORE.whatsapp) { toast("رقم واتساب المتجر غير مضبوط بعد"); return; }
  const t = cartTotals();
  const d = new Date();
  const orderNo = `ND-${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}-${Math.floor(1000 + Math.random() * 9000)}`;
  const base = location.href.split("#")[0].split("?")[0];
  let m = `🌸 *طلب جديد — ${STORE.name}*\nرقم الطلب: *${orderNo}*\n━━━━━━━━━━\n`;
  Object.entries(CART).forEach(([id, q], i) => {
    const p = BY_ID.get(id); if (!p) return;
    m += `\n*${i + 1}.* ${p.brand && !p.search.includes(norm(p.brand)) ? p.brand + " — " : ""}${p.name}\n    الكمية: ${q}${p.price ? ` · ${fmt(p.price * q)}` : " · السعر يتأكد"}\n    ${base}#p=${encodeURIComponent(id)}\n`;
  });
  m += `\n━━━━━━━━━━\nالمجموع: ${fmt(t.sub)}\nالتوصيل: ${t.ship ? fmt(t.ship) : "مجاني 🎉"}\n*الإجمالي: ${fmt(t.total)}*\n`;
  m += `\n👤 ${v.name.trim()}\n📞 ${phone}\n📍 ${v.gov} — ${v.addr.trim()}\n`;
  if (String(v.note || "").trim()) m += `📝 ${String(v.note).trim()}\n`;
  if (PROFILE) m += `\n✨ نوع البشرة (من الاختبار): ${PROFILE.skin}${PROFILE.concerns.length ? " · " + PROFILE.concerns.join("، ") : ""}\n`;
  m += `\n💵 الدفع عند الاستلام`;
  const orders = store.get("orders", []);
  orders.unshift({ no: orderNo, at: Date.now(), total: t.total, items: { ...CART } });
  store.set("orders", orders.slice(0, 20));
  window.open(`https://wa.me/${STORE.whatsapp}?text=${encodeURIComponent(m)}`, "_blank");
  CART = {}; saveAll(); renderCounts(); checkoutStep = false;
  $("#cartBody").innerHTML = `<div class="d-empty" style="padding-top:30px">
    <div style="width:90px;height:90px;border-radius:50%;background:var(--sage-bg);color:var(--ok);display:grid;place-items:center;margin:0 auto 16px"><svg class="i" style="width:44px;height:44px;margin:0;color:var(--ok)"><use href="#i-check"/></svg></div>
    <h3>شكراً ${esc(v.name.trim().split(" ")[0])}! 🌸</h3><p>طلبج رقم <b>${orderNo}</b> انفتح بواتساب — بس اضغطي إرسال، وراح نتواصل وياج للتأكيد.</p></div>`;
  $("#cartFoot").innerHTML = `<button class="btn btn-ghost btn-block" data-close>متابعة التسوّق</button>`;
  $$(".quick-add.done").forEach(b => { b.classList.remove("done"); b.innerHTML = `<svg class="i"><use href="#i-plus"/></svg>`; });
  confetti();
}

function renderWish() {
  const items = WISH.map(id => BY_ID.get(id)).filter(Boolean);
  $("#wishN").textContent = items.length ? `(${AR_NUM(items.length)})` : "";
  $("#wishBody").innerHTML = items.length ? items.map(p => `
    <div class="ci">${imgOr(p)}
      <div class="ci-info">
        <div style="display:flex;justify-content:space-between;gap:8px"><span class="ci-name" data-open-p="${esc(p.id)}" style="cursor:pointer">${esc(p.name)}</span><button class="ci-del" data-wish="${esc(p.id)}" aria-label="حذف"><svg class="i" style="width:16px"><use href="#i-x"/></svg></button></div>
        <span class="card-meta">${esc(p.category)}</span>
        <div class="ci-row"><b style="font-size:.9rem">${p.price ? fmt(p.price) : "السعر عند الطلب"}</b><button class="mini" data-add="${esc(p.id)}"><svg class="i"><use href="#i-bag"/></svg> للسلة</button></div>
      </div></div>`).join("")
    : `<div class="d-empty"><svg class="i"><use href="#i-heart"/></svg><h3>ما عندج مفضلات بعد</h3><p>اضغطي على القلب ♡ بأي منتج حتى تحفظيه هنا</p></div>`;
}

/* ───────────────────────── product sheet ───────────────────────── */

let openedHere = false;

function openProduct(id) {
  if (!BY_ID.has(id)) return;
  if ($("#sheet").classList.contains("on") && location.hash.startsWith("#p=")) {
    // already looking at a product: swap it in place so "back" closes the sheet
    history.replaceState(history.state, "", "#p=" + encodeURIComponent(id));
    return routeFromHash();
  }
  openedHere = true;
  location.hash = "p=" + encodeURIComponent(id);
}

function routeFromHash() {
  const m = location.hash.match(/^#p=(.+)$/);
  if (m) {
    const id = decodeURIComponent(m[1]);
    if (BY_ID.has(id)) return showSheet(id);
  }
  if ($("#sheet").classList.contains("on")) hideLayer($("#sheet"));
}

function showSheet(id) {
  const p = BY_ID.get(id);
  RECENT = [id, ...RECENT.filter(x => x !== id)].slice(0, 12); saveAll(); renderRecent();
  const imgs = p.images;
  const ingr = p.ingredients.map(k => INGREDIENTS.find(i => i.k === k));
  const steps = ROUTINES.pm.full.includes(p.category) || ROUTINES.am.full.includes(p.category)
    ? (ROUTINES.am.full.includes(p.category) ? ROUTINES.am.full : ROUTINES.pm.full) : null;
  const stepIdx = steps ? steps.indexOf(p.category) : -1;
  const pairs = CORE_STEPS.filter(c => c !== p.category).map(c => pick(c, null)).filter(Boolean);
  const inWish = WISH.includes(id);
  const fit = PROFILE ? (matches(p) ? `<div class="box" style="background:var(--sage-bg)"><h4 style="color:var(--sage)">✓ مناسب لبشرتج</h4><p>يتماشى ويه نتيجة اختبارج: بشرة ${esc(PROFILE.skin)}${PROFILE.concerns.length ? " · " + esc(PROFILE.concerns.join("، ")) : ""}</p></div>` : "") : "";
  $("#sheetIn").innerHTML = `
    <div class="gal">
      <div class="gal-track" id="galTrack">${imgs.length ? imgs.map((s, i) => `<img src="${esc(s)}" alt="${esc(p.name)} ${i + 1}" ${i ? 'loading="lazy"' : ""} data-zoom="${esc(s)}">`).join("") : `<div class="noimg"><svg class="i" style="width:90px;height:90px;stroke-width:1"><use href="#${catMeta(p.category).ic}"/></svg></div>`}</div>
      ${imgs.length > 1 ? `<div class="gal-dots">${imgs.map((_, i) => `<i class="${i ? "" : "on"}"></i>`).join("")}</div>
      <div class="gal-thumbs">${imgs.slice(0, 6).map((s, i) => `<button class="${i ? "" : "on"}" data-gal="${i}"><img src="${esc(s)}" alt="" loading="lazy"></button>`).join("")}</div>` : ""}
    </div>
    <div class="info">
      ${p.brand ? `<span class="brand-l">${esc(p.brand)}</span>` : ""}
      <h2>${esc(p.name)}</h2>
      <div class="chiprow">
        ${p.isNew ? `<span class="badge new">جديد</span>` : ""}
        <span class="tag">${esc(p.category)}</span>${p.volume ? `<span class="tag">${esc(p.volume)}</span>` : ""}
        ${(p.allSkins ? ["كل أنواع البشرة"] : p.skins.map(s => "بشرة " + s)).map(s => `<span class="tag sage">${esc(s)}</span>`).join("")}
        ${p.concerns.map(c => `<span class="tag">${esc(c)}</span>`).join("")}
      </div>
      <div>${p.price ? `<span class="price">${Number(p.price).toLocaleString("en-US")} <small>د.ع</small></span>` : `<span class="price ask">السعر عند الطلب — راسلينا</span>`}</div>
      ${p.description ? `<p class="desc">${esc(p.description.replace(/ · /g, "\n"))}</p>` : ""}
      ${fit}
      ${ingr.length ? `<div class="box"><h4>🧪 المكونات الفعالة</h4><div class="ing-list">${ingr.map(i => `<div><b>${esc(i.ar)}</b><span>${esc(i.d)}</span></div>`).join("")}</div></div>` : ""}
      <div class="box"><h4>💡 طريقة الاستخدام</h4><ol>${catMeta(p.category).use.map(u => `<li>${esc(u)}</li>`).join("")}</ol>
        ${stepIdx >= 0 ? `<p style="margin-top:10px">خطوة <b>${AR_NUM(stepIdx + 1)}</b> من ${AR_NUM(steps.length)} بالروتين</p><div class="step-ind">${steps.map((_, i) => `<i class="${i <= stepIdx ? "on" : ""}"></i>`).join("")}</div>` : ""}</div>
      <div class="mini-actions">
        <button class="mini ${inWish ? "on" : ""}" data-wish="${esc(id)}"><svg class="i"><use href="#i-heart"/></svg> المفضلة</button>
        <button class="mini" data-share="${esc(id)}"><svg class="i"><use href="#i-share"/></svg> مشاركة</button>
        ${STORE.whatsapp ? `<a class="mini" target="_blank" rel="noopener" href="https://wa.me/${esc(STORE.whatsapp)}?text=${encodeURIComponent(`مرحبا، عندي سؤال عن: ${p.name}\n${location.href.split("#")[0]}#p=${encodeURIComponent(id)}`)}"><svg class="i"><use href="#i-wa"/></svg> اسألينا</a>` : ""}
        ${p.link ? `<a class="mini" target="_blank" rel="noopener" href="${esc(p.link)}"><svg class="i"><use href="#i-tg"/></svg> المنشور</a>` : ""}
      </div>
      ${pairs.length ? `<div><h4 style="font-size:.95rem;margin-bottom:10px">✨ كمّلي الروتين وياه</h4><div class="pairs">${pairs.map(q => `<button class="pair" data-open-p="${esc(q.id)}">${imgOr(q)}<div><b>${esc(q.category)}</b><span>${esc(q.name)}</span></div></button>`).join("")}</div></div>` : ""}
      <div class="buy">
        <div class="qty"><button id="sq-plus" aria-label="زيادة">+</button><span id="sq">١</span><button id="sq-minus" aria-label="نقصان">−</button></div>
        <button class="btn btn-primary" id="sheetAdd" data-id="${esc(id)}"><svg class="i"><use href="#i-bag"/></svg> أضيفي للسلة${p.price ? " · " + fmt(p.price) : ""}</button>
      </div>
    </div>`;
  let q = 1;
  const upd = () => { $("#sq").textContent = AR_NUM(q); $("#sheetAdd").lastChild.textContent = ` أضيفي للسلة${p.price ? " · " + fmt(p.price * q) : ""}`; };
  $("#sq-plus").onclick = () => { q = Math.min(20, q + 1); upd(); };
  $("#sq-minus").onclick = () => { q = Math.max(1, q - 1); upd(); };
  $("#sheetAdd").onclick = e => addToCart(id, q, e.currentTarget);
  const track = $("#galTrack");
  track.onscroll = () => {
    const i = Math.round(Math.abs(track.scrollLeft) / track.clientWidth);
    $$(".gal-dots i").forEach((d, k) => d.classList.toggle("on", k === i));
    $$(".gal-thumbs button").forEach((d, k) => d.classList.toggle("on", k === i));
  };
  $("#sheetIn").scrollTop = 0;
  showLayer($("#sheet"));
}

async function share(id) {
  const p = BY_ID.get(id);
  const url = location.href.split("#")[0] + "#p=" + encodeURIComponent(id);
  const text = `${p.name}${p.price ? " — " + fmt(p.price) : ""}\nمن ${STORE.name} 🌸`;
  if (navigator.share) { try { await navigator.share({ title: p.name, text, url }); } catch {} return; }
  try { await navigator.clipboard.writeText(text + "\n" + url); toast("انسخ الرابط ✓"); } catch { prompt("انسخي الرابط:", url); }
}

/* ───────────────────────── skin quiz ───────────────────────── */

const QUIZ = [
  { k: "skin", t: "شنو نوع بشرتج؟", s: "فكري شلون تكون بشرتج بعد ساعتين من غسلها بدون ما تحطين شي", opts: SKINS.map(s => ({ v: s.ar, b: "بشرة " + s.ar, d: s.d, em: s.em })) },
  { k: "concerns", multi: 3, t: "شنو أكثر شي يزعجج؟", s: "اختاري لحد ٣ — نركز عليهن بالروتين", opts: CONCERNS.map(c => ({ v: c.ar, b: c.t, d: c.sub, em: { "حبوب": "🔴", "تصبغات": "🟤", "نضارة": "🌟", "جفاف": "🏜️", "تجاعيد": "⏳", "مسامات": "🔍", "حساسية": "🌡️", "هالات": "👁️" }[c.ar] })) },
  { k: "level", t: "شكد وقت تحبين تعطين لروتينج؟", s: "ما في جواب غلط — الاستمرارية أهم من عدد الخطوات", opts: [{ v: "simple", b: "بسيط وسريع", d: "٣ خطوات الصبح و٣ بالليل", em: "⚡" }, { v: "full", b: "روتين متكامل", d: "أحب أدلل بشرتي بكل الخطوات", em: "🧖‍♀️" }] },
  { k: "budget", t: "شنو ميزانيتج للمنتج الواحد؟", s: "نختار لج الأنسب ضمن ميزانيتج", opts: [{ v: 20000, b: "اقتصادية", d: "لحد ٢٠ ألف", em: "💚" }, { v: 40000, b: "متوسطة", d: "لحد ٤٠ ألف", em: "💛" }, { v: 0, b: "بدون حدود", d: "المهم النتيجة", em: "💎" }] },
];
let qi = 0, QA = {}, resultTod = "am";

function openQuiz() {
  qi = 0; QA = PROFILE ? { ...PROFILE, concerns: [...PROFILE.concerns] } : { concerns: [] };
  if (PROFILE) { renderQuizResult(); } else renderQuiz();
  showLayer($("#quiz"));
}

function renderQuiz() {
  const q = QUIZ[qi];
  $("#qProg").style.width = `${(qi / QUIZ.length) * 100 + 6}%`;
  $("#qCount").textContent = `${AR_NUM(qi + 1)} / ${AR_NUM(QUIZ.length)}`;
  const sel = v => q.multi ? (QA.concerns || []).includes(v) : QA[q.k] === v;
  $("#qBody").innerHTML = `<h3>${q.t}</h3><p class="sub">${q.s}</p>
    <div class="opts">${q.opts.map((o, i) => `<button class="opt ${sel(o.v) ? "on" : ""}" data-qv="${esc(o.v)}" style="animation-delay:${i * 45}ms"><span class="em">${o.em || ""}</span><span><b>${esc(o.b)}</b><small>${esc(o.d || "")}</small></span></button>`).join("")}</div>
    <div class="q-nav">${qi ? `<button class="btn btn-ghost" id="qBack"><svg class="i"><use href="#i-back"/></svg> رجوع</button>` : "<span></span>"}
    ${q.multi ? `<button class="btn btn-primary" id="qNext" ${(QA.concerns || []).length ? "" : "disabled"}>التالي <svg class="i"><use href="#i-arrow"/></svg></button>` : ""}</div>`;
}

function quizPick(raw) {
  const q = QUIZ[qi];
  const v = typeof q.opts[0].v === "number" ? Number(raw) : raw;
  if (q.multi) {
    const c = QA.concerns || (QA.concerns = []);
    const i = c.indexOf(v);
    if (i >= 0) c.splice(i, 1); else { if (c.length >= q.multi) c.shift(); c.push(v); }
    renderQuiz();
    return;
  }
  QA[q.k] = v;
  renderQuiz();
  setTimeout(() => quizNext(), 260);
}

function quizNext() {
  if (qi < QUIZ.length - 1) { qi++; renderQuiz(); return; }
  PROFILE = { skin: QA.skin, concerns: QA.concerns || [], level: QA.level || "full", budget: Number(QA.budget) || 0 };
  store.set("profile", PROFILE);
  renderAll();
  renderQuizResult(true);
}

const SKIN_TIPS = {
  "دهنية": ["لا تتركين المرطب — البشرة الدهنية تحتاج ترطيب خفيف (جل) حتى ما تعوض بدهون أكثر", "غسول لطيف مرتين باليوم كافي، الغسل الزايد يزيد الدهون"],
  "جافة": ["اغسلي بماي فاتر مو حار، وحطي المرطب والبشرة بعدها رطبة شوية", "دوري على السيراميد والهيالورونيك بالمكونات"],
  "مختلطة": ["ركزي المرطب الأثقل على الخدود والأخف على المنطقة T", "ماسك طين للمنطقة T مرة بالأسبوع يفرق"],
  "حساسة": ["جربي أي منتج جديد على جزء صغير قبل ٢٤ ساعة", "ابتعدي عن العطور والكحول، وقللي المقشرات القوية"],
  "عادية": ["حافظي على التوازن: غسول لطيف، مرطب، وواقي شمس يومياً", "مضاد أكسدة مثل فيتامين C الصبح يحافظ على النضارة"],
};
const CONCERN_TIPS = {
  "حبوب": "لا تعصرين الحبوب — تترك آثار وتنشر البكتيريا. غيري كيس المخدة كل أسبوع.",
  "تصبغات": "واقي الشمس كل يوم هو نص العلاج — بدونه أي سيروم تفتيح ما يفيد.",
  "تجاعيد": "الريتينول بالليل والواقي بالنهار هم أقوى ثنائي ضد التجاعيد.",
  "جفاف": "اشربي ماي كافي، واستخدمي مرطب أغنى بالليل.",
  "مسامات": "النياسيناميد والساليسيليك أسيد أفضل أصدقاء المسامات.",
  "حساسية": "قللي عدد المنتجات وركزي على ترميم الحاجز بالسيراميد والسنتيلا.",
  "نضارة": "فيتامين C الصبح + تقشير لطيف مرة أو مرتين بالأسبوع = جلو طبيعي.",
  "هالات": "النوم الكافي وكريم عيون بالكافيين أو الببتيدات يخففها تدريجياً.",
};

function renderQuizResult(fresh) {
  $("#qProg").style.width = "100%";
  $("#qCount").textContent = "النتيجة";
  const steps = routineFor(resultTod);
  const ps = steps.map(s => s.p).filter(Boolean);
  const total = ps.reduce((a, p) => a + p.price, 0);
  const tips = [...(SKIN_TIPS[PROFILE.skin] || []).slice(0, 1), ...PROFILE.concerns.map(c => CONCERN_TIPS[c]).filter(Boolean)].slice(0, 3);
  $("#qBody").innerHTML = `
    <div class="result-hero">
      <span class="kicker">${fresh ? "Your skin profile" : "روتينج المحفوظ"}</span>
      <h3>بشرتج ${esc(PROFILE.skin)} ✨</h3>
      <p>جهزنالج روتين ${PROFILE.level === "simple" ? "بسيط" : "متكامل"} مبني على احتياج بشرتج${PROFILE.budget ? " وضمن ميزانيتج" : ""}.</p>
      <div class="chiprow">${PROFILE.concerns.map(c => `<span class="tag">${esc(c)}</span>`).join("")}</div>
    </div>
    <div class="r-tabs">
      <button class="chip ${resultTod === "am" ? "active" : ""}" data-rtod="am">☀️ روتين الصباح</button>
      <button class="chip ${resultTod === "pm" ? "active" : ""}" data-rtod="pm">🌙 روتين المساء</button>
    </div>
    <div class="r-list">${steps.map((s, i) => `
      <div class="r-item" style="animation-delay:${i * 60}ms" ${s.p ? `data-open-p="${esc(s.p.id)}"` : ""}>
        <span class="num">${AR_NUM(i + 1)}</span>
        ${s.p ? imgOr(s.p) : `<span class="ph"><svg class="i"><use href="#${catMeta(s.cat).ic}"/></svg></span>`}
        <div class="t"><small>${esc(s.cat)}</small><div>${s.p ? esc(s.p.name) : "قريباً بالمتجر"}</div></div>
        <span class="p">${s.p ? (s.p.price ? fmt(s.p.price) : "—") : ""}</span>
      </div>`).join("")}</div>
    ${tips.length ? `<div class="tips">${tips.map(t => `<div>💡 <span>${esc(t)}</span></div>`).join("")}</div>` : ""}
    <div class="q-nav" style="flex-wrap:wrap">
      <button class="btn btn-ghost" id="qRedo">↺ إعادة الاختبار</button>
      <button class="btn btn-accent" id="qAddAll" ${ps.length ? "" : "disabled"} style="flex:1"><svg class="i"><use href="#i-bag"/></svg> أضيفي الروتين${total ? " · " + fmt(total) : ""}</button>
    </div>`;
  if (fresh) confetti();
}

function addRoutine(tod, el) {
  const ps = routineFor(tod).map(s => s.p).filter(Boolean);
  ps.forEach(p => { if (!CART[p.id]) CART[p.id] = 1; });
  saveAll(); renderCounts(); renderGrid();
  if (el) fly(el);
  toast(`انضاف الروتين (${AR_NUM(ps.length)} منتجات) للسلة ✨ <button data-open="cart">عرض السلة</button>`);
}

/* ───────────────────────── filters panel ───────────────────────── */

function renderFilterPanel() {
  const brands = [...new Set(PRODUCTS.map(p => p.brand).filter(Boolean))].sort();
  const prices = PRODUCTS.map(p => p.price).filter(Boolean);
  const maxP = prices.length ? Math.ceil(Math.max(...prices) / 5000) * 5000 : 0;
  $("#filterBody").innerHTML = `
    <div class="fgroup"><h4>نوع البشرة</h4><div class="chips">${SKINS.map(s => `<button class="chip ${F.skins.has(s.ar) ? "active" : ""}" data-fskin="${esc(s.ar)}">${s.em} ${esc(s.ar)}</button>`).join("")}</div></div>
    <div class="fgroup"><h4>المشكلة</h4><div class="chips">${CONCERNS.map(c => `<button class="chip ${F.concern === c.ar ? "active" : ""}" data-fconcern="${esc(c.ar)}">${esc(c.ar)}</button>`).join("")}</div></div>
    ${maxP ? `<div class="fgroup"><h4>السعر</h4><div class="range"><span class="val" id="rangeVal">${F.max ? "حتى " + fmt(F.max) : "كل الأسعار"}</span>
      <input type="range" id="range" min="5000" max="${maxP}" step="5000" value="${F.max || maxP}" aria-label="أعلى سعر"></div></div>` : ""}
    ${brands.length ? `<div class="fgroup"><h4>الماركة</h4><div class="chips">${brands.map(b => `<button class="chip latin" style="font-style:normal" data-fbrand="${esc(b)}" ${F.brands.has(b) ? 'data-on' : ""}>${esc(b)}</button>`).join("")}</div></div>` : ""}
    <div class="fgroup"><h4>المكوّن</h4><div class="chips">${INGREDIENTS.filter(i => PRODUCTS.some(p => p.ingredients.includes(i.k))).map(i => `<button class="chip ${F.ingr === i.k ? "active" : ""}" data-fingr="${i.k}">${esc(i.ar)}</button>`).join("") || `<span class="note">ما في بيانات مكونات بعد</span>`}</div></div>`;
  $$("[data-fbrand][data-on]").forEach(b => b.classList.add("active"));
  const r = $("#range");
  if (r) r.oninput = () => { F.max = Number(r.value) >= Number(r.max) ? 0 : Number(r.value); $("#rangeVal").textContent = F.max ? "حتى " + fmt(F.max) : "كل الأسعار"; refresh(false); };
}

function refresh(scroll = true) {
  shown = PAGE;
  renderGrid();
  $$("#catRail .cat-pill").forEach(b => b.classList.toggle("active", b.dataset.cat === F.cat));
  $$("#catChips .chip").forEach(b => b.classList.toggle("active", b.dataset.cat === F.cat));
  if (scroll) {
    const y = $("#shop").getBoundingClientRect().top + scrollY - 70;
    if (scrollY < y - 10 || scrollY > y + 400) scrollTo({ top: y, behavior: "smooth" });
  }
}

/* ───────────────────────── layers ───────────────────────── */

function showLayer(el) {
  $$(".drawer.on,.sheet.on,.modal.on").forEach(x => { if (x !== el) hideLayer(x, true); });
  el.classList.add("on");
  el.setAttribute("aria-hidden", "false");
  $("#scrim").classList.add("on");
  document.body.classList.add("lock");
  const f = el.querySelector("[data-close]"); if (f) setTimeout(() => f.focus({ preventScroll: true }), 50);
}

function hideLayer(el, keepScrim) {
  if (el.id === "sheet" && location.hash.startsWith("#p=")) {
    if (openedHere) { openedHere = false; history.back(); }
    else history.replaceState(null, "", location.pathname + location.search);
  }
  el.classList.remove("on");
  el.setAttribute("aria-hidden", "true");
  if (!keepScrim && !$$(".drawer.on,.sheet.on,.modal.on").length) { $("#scrim").classList.remove("on"); document.body.classList.remove("lock"); }
}

function closeAll() { $$(".drawer.on,.sheet.on,.modal.on").forEach(x => hideLayer(x)); $("#zoom").classList.remove("on"); }

function openDrawer(name) {
  if (name === "cart") { checkoutStep = false; renderCart(); }
  if (name === "wish") renderWish();
  if (name === "filters") renderFilterPanel();
  showLayer($("#" + name));
}

/* ───────────────────────── toast & confetti ───────────────────────── */

let toastT;
function toast(html) {
  const t = $("#toast");
  t.innerHTML = html;
  t.classList.add("on");
  clearTimeout(toastT);
  toastT = setTimeout(() => t.classList.remove("on"), 2600);
}

function confetti() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const colors = ["#C46F52", "#F2C6B1", "#8EA488", "#C5A066", "#E8A9A0"];
  for (let i = 0; i < 46; i++) {
    const d = document.createElement("i");
    const s = 6 + Math.random() * 8;
    d.style.cssText = `position:fixed;z-index:99;top:-20px;left:${Math.random() * 100}vw;width:${s}px;height:${s * (Math.random() > .5 ? 1 : .45)}px;background:${colors[i % 5]};border-radius:${Math.random() > .5 ? "50%" : "2px"};pointer-events:none`;
    document.body.appendChild(d);
    d.animate([{ transform: "translateY(0) rotate(0)", opacity: 1 }, { transform: `translate(${(Math.random() - .5) * 200}px,${innerHeight + 40}px) rotate(${Math.random() * 720}deg)`, opacity: .8 }],
      { duration: 1800 + Math.random() * 1400, easing: "cubic-bezier(.2,.6,.4,1)", delay: Math.random() * 300 }).onfinish = () => d.remove();
  }
}

/* ───────────────────────── events ───────────────────────── */

function bindUI() {
  // theme
  const setThemeColor = () => $("#themeColor").content = document.documentElement.dataset.theme === "night" ? "#15110E" : "#FBF6F1";
  setThemeColor();
  $("#themeBtn").onclick = () => {
    const night = document.documentElement.dataset.theme !== "night";
    if (night) document.documentElement.dataset.theme = "night"; else delete document.documentElement.dataset.theme;
    store.set("theme", night ? "night" : "day");
    try { localStorage.setItem("nada.theme", night ? "night" : "day"); } catch {}
    setThemeColor();
    TOD = night ? "pm" : "am"; renderRoutine();
  };
  // header shadow + reveal
  const top = $("#top");
  addEventListener("scroll", () => top.classList.toggle("scrolled", scrollY > 10), { passive: true });
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .08 });
  $$(".reveal").forEach(el => io.observe(el));
  // auto "load more" when the button scrolls into view
  const more = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting && !$("#moreWrap").hidden) { shown += PAGE; renderGrid(); } }), { rootMargin: "400px" });
  more.observe($("#moreWrap"));
  // search (debounced)
  let st;
  $("#q").addEventListener("input", e => { clearTimeout(st); st = setTimeout(() => { F.q = e.target.value.trim(); refresh(!!F.q); }, 220); });
  $("#sort").onchange = e => {
    if (e.target.value === "match" && !PROFILE) { e.target.value = F.sort; toast("سوي اختبار البشرة أول حتى نرتب لج حسب بشرتج"); openQuiz(); return; }
    F.sort = e.target.value; refresh(false);
  };
  $("#cartBtn").onclick = () => openDrawer("cart");
  $("#wishBtn").onclick = () => openDrawer("wish");
  $("#filterBtn").onclick = () => openDrawer("filters");
  $("#scrim").onclick = closeAll;
  $("#zoom").onclick = () => $("#zoom").classList.remove("on");
  $("#clearFilters").onclick = () => { resetFilters(); renderFilterPanel(); };
  $$(".tod-switch button").forEach(b => b.onclick = () => { TOD = b.dataset.tod; renderRoutine(); });
  $("#addRoutine").onclick = e => addRoutine(TOD, e.currentTarget);
  addEventListener("hashchange", () => { openedHere = openedHere && location.hash.startsWith("#p="); routeFromHash(); });
  addEventListener("keydown", e => {
    if (e.key === "Escape") { if ($("#zoom").classList.contains("on")) $("#zoom").classList.remove("on"); else closeAll(); }
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") { e.preventDefault(); $("#q").focus(); }
    if (e.key === "Enter" && document.activeElement.classList.contains("card")) openProduct(document.activeElement.dataset.id);
  });

  // one delegated click handler for everything rendered dynamically
  document.addEventListener("click", e => {
    const t = e.target.closest("button,a,[data-open-p],[data-id],[data-cat-jump]");
    if (!t) return;
    const d = t.dataset;
    if (d.close !== undefined) { const layer = t.closest(".drawer,.sheet,.modal"); if (layer) hideLayer(layer); return; }
    if (t.hasAttribute("data-open-quiz")) { e.preventDefault(); openQuiz(); return; }
    if (d.open) { e.preventDefault(); openDrawer(d.open); return; }
    if (d.wish) { e.stopPropagation(); toggleWish(d.wish); return; }
    if (d.add) { e.stopPropagation(); addToCart(d.add, 1, t); return; }
    if (d.share) { share(d.share); return; }
    if (d.zoom) { $("#zoom img").src = d.zoom; $("#zoom").classList.add("on"); return; }
    if (d.gal) { const tr = $("#galTrack"); tr.scrollTo({ left: -Number(d.gal) * tr.clientWidth * (getComputedStyle(tr).direction === "rtl" ? 1 : -1), behavior: "smooth" }); return; }
    if (d.cat !== undefined && (t.classList.contains("cat-pill") || t.classList.contains("chip") || t.closest("#footCats"))) {
      F.cat = d.cat; refresh(t.classList.contains("cat-pill") || !!t.closest("#footCats")); return;
    }
    if (d.catJump) { F.cat = d.catJump; refresh(); return; }
    if (d.concern) { F.concern = F.concern === d.concern ? null : d.concern; F.cat = "الكل"; refresh(); return; }
    if (d.ingr && t.classList.contains("ingr")) { F.ingr = F.ingr === d.ingr ? null : d.ingr; F.cat = "الكل"; refresh(); return; }
    if (d.unfilter) {
      const k = d.unfilter;
      if (k === "q") { F.q = ""; $("#q").value = ""; } else if (k === "concern") F.concern = null; else if (k === "ingr") F.ingr = null; else if (k === "max") F.max = 0;
      else if (k.startsWith("skin:")) F.skins.delete(k.slice(5)); else if (k.startsWith("brand:")) F.brands.delete(k.slice(6));
      refresh(false); return;
    }
    if (t.hasAttribute("data-reset")) { resetFilters(); return; }
    if (d.fskin) { F.skins.has(d.fskin) ? F.skins.delete(d.fskin) : F.skins.add(d.fskin); t.classList.toggle("active"); refresh(false); return; }
    if (d.fbrand) { F.brands.has(d.fbrand) ? F.brands.delete(d.fbrand) : F.brands.add(d.fbrand); t.classList.toggle("active"); refresh(false); return; }
    if (d.fconcern) { F.concern = F.concern === d.fconcern ? null : d.fconcern; renderFilterPanel(); refresh(false); return; }
    if (d.fingr) { F.ingr = F.ingr === d.fingr ? null : d.fingr; renderFilterPanel(); refresh(false); return; }
    if (d.q && d.d) { const id = d.q; CART[id] = Math.max(0, (CART[id] || 0) + Number(d.d)); if (!CART[id]) delete CART[id]; saveAll(); renderCounts(); renderCart(); renderGrid(); return; }
    if (d.del) { delete CART[d.del]; saveAll(); renderCounts(); renderCart(); renderGrid(); return; }
    if (d.qv !== undefined) { quizPick(d.qv); return; }
    if (d.rtod) { resultTod = d.rtod; renderQuizResult(); return; }
    if (t.id === "qNext") { quizNext(); return; }
    if (t.id === "qBack") { qi = Math.max(0, qi - 1); renderQuiz(); return; }
    if (t.id === "qRedo") { qi = 0; QA = { concerns: [] }; renderQuiz(); return; }
    if (t.id === "qAddAll") { addRoutine(resultTod, t); hideLayer($("#quiz")); setTimeout(() => openDrawer("cart"), 350); return; }
    if (t.id === "toCheckout") { checkoutStep = true; renderCart(); $("#cartBody").scrollTop = 0; return; }
    if (t.id === "backToCart") { checkoutStep = false; renderCart(); return; }
    if (t.id === "sendOrder") { sendOrder(); return; }
    if (t.id === "moreBtn") { shown += PAGE; renderGrid(); return; }
    if (t.hasAttribute("data-go-shop")) { closeAll(); setTimeout(() => $("#shop").scrollIntoView({ behavior: "smooth" }), 200); return; }
    if (d.openP) { openProduct(d.openP); return; }
    if (t.classList.contains("card") && d.id) { openProduct(d.id); return; }
    if (t.closest(".bnav") && t.tagName === "A") { $$(".bnav .on").forEach(x => x.classList.remove("on")); t.classList.add("on"); }
  });
  // clear a field's error as soon as she types
  document.addEventListener("input", e => { const f = e.target.closest(".field.err"); if (f) f.classList.remove("err"); });
}

function resetFilters() {
  Object.assign(F, { cat: "الكل", concern: null, ingr: null, max: 0, q: "" });
  F.skins.clear(); F.brands.clear(); $("#q").value = "";
  refresh(false);
}

/* offline support + "add to home screen" */
if ("serviceWorker" in navigator && location.protocol === "https:") {
  addEventListener("load", () => navigator.serviceWorker.register("sw.js").catch(() => {}));
}
