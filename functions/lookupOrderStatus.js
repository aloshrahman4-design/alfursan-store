/**
 * lookupOrderStatus — ترجع حالة طلب من رمز التتبع (4 رموز) اللي تاخذه الزبونة
 * برسالة الواتساب وقت الطلب. عامة (بدون secret) وقراءة فقط: ترجع الحالة
 * وتاريخ آخر تحديث بس، بدون أي بيانات ثانية عن الطلب.
 *
 * GET  ?orderNumber=AB12   أو   POST { orderNumber: "AB12" }
 */

const { onRequest } = require("firebase-functions/v2/https");
const { initializeApp, getApps } = require("firebase-admin/app");
const { getFirestore } = require("firebase-admin/firestore");

if (!getApps().length) initializeApp();
const db = getFirestore();

exports.lookupOrderStatus = onRequest({ region: "europe-west1", cors: true }, async (req, res) => {
  if (req.method !== "GET" && req.method !== "POST") {
    return res.status(405).json({ success: false, error: "method_not_allowed" });
  }

  const raw = req.method === "GET" ? req.query?.orderNumber : req.body?.orderNumber;
  const code = String(raw || "").trim().toUpperCase();
  if (!/^[0-9A-Z]{4}$/.test(code)) {
    return res.status(400).json({ success: false, error: "invalid_order_number" });
  }

  try {
    const snap = await db.collection("orders").where("orderNumber", "==", code).limit(1).get();
    if (snap.empty) {
      return res.status(404).json({ success: false, error: "not_found" });
    }
    const data = snap.docs[0].data();
    const updatedAt = data.updatedAt?.toDate ? data.updatedAt.toDate().toISOString() : null;
    return res.status(200).json({ success: true, orderNumber: code, status: data.status || "تجهيز", updatedAt });
  } catch (e) {
    return res.status(500).json({ success: false, error: "server_error" });
  }
});
