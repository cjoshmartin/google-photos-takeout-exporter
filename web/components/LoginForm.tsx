"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, errorText } from "@/lib/api";

const SESSION_DAYS = 30;

function safeNext(n: string | null): string {
  return n && n.startsWith("/") && !n.startsWith("//") && !n.startsWith("/login") ? n : "/";
}

export function LoginForm() {
  const next = safeNext(useSearchParams().get("next"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pw = useRef<HTMLInputElement>(null);

  useEffect(() => {
    // already signed in on this device: go straight on
    api<{ signedIn: boolean }>("/api/session")
      .then((s) => s.signedIn && window.location.replace(next))
      .catch(() => {});
  }, [next]);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ ok: boolean; next: string }>("/api/login", {
        body: { password: pw.current?.value ?? "", next },
      });
      window.location.replace(safeNext(r.next));
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
      pw.current?.select();
      pw.current?.focus();
    }
  }

  return (
    <div className="login card">
      <h1>Sign in to the Takeout import</h1>
      {error && (
        <div className="notice err" role="alert" id="login-error">
          {error}
        </div>
      )}
      <form onSubmit={submit} noValidate>
        {/* lets password managers file the password under a name */}
        <input className="vh" type="text" name="username" defaultValue="takeout" autoComplete="username" tabIndex={-1} aria-hidden="true" />
        <label htmlFor="pw">Dashboard password</label>
        <input
          ref={pw}
          id="pw"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          autoFocus
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "login-error" : undefined}
        />
        <button className="primary" type="submit" aria-disabled={busy || undefined}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      <p className="small">You stay signed in on this device for {SESSION_DAYS} days.</p>
    </div>
  );
}
