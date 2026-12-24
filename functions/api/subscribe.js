const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const UNAVAILABLE = {
  ok: false,
  error: "Subscription is temporarily unavailable. Please try again shortly.",
};

function json(body, status) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

export async function onRequestPost({ request, env }) {
  let body;
  try {
    body = await request.json();
  } catch {
    return json({ ok: false, error: "Please enter a valid email address." }, 400);
  }

  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return json({ ok: false, error: "Please enter a valid email address." }, 400);
  }

  if (typeof body.website === "string" && body.website.length > 0) {
    return json({
      ok: true,
      status: "subscribed",
      message: "You're subscribed! Thanks for joining.",
    });
  }

  const email = String(body.email || "").trim().toLowerCase();
  if (email.length > 254 || !EMAIL_RE.test(email)) {
    return json({ ok: false, error: "Please enter a valid email address." }, 400);
  }

  try {
    if (!env.DB) {
      return json(UNAVAILABLE, 500);
    }

    const source = String(body.source || "homepage").slice(0, 64);
    const createdAt = new Date().toISOString();
    const res = await env.DB.prepare(
      "INSERT OR IGNORE INTO subscribers (email, source, created_at) VALUES (?, ?, ?)"
    )
      .bind(email, source, createdAt)
      .run();

    if (res.meta?.changes > 0) {
      return json({
        ok: true,
        status: "subscribed",
        message: "You're subscribed! Thanks for joining Weekly Field Notes.",
      });
    }

    if (res.meta?.changes === 0) {
      return json({
        ok: true,
        status: "already_subscribed",
        message: "You're already on the list — thanks!",
      });
    }

    return json(UNAVAILABLE, 500);
  } catch {
    return json(UNAVAILABLE, 500);
  }
}

export function onRequestOptions() {
  return new Response(null, { status: 204 });
}
