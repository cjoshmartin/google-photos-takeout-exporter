"use client";

import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";

// One polite live region for the whole app: screen readers read each message once, after what they're
// reading now, without moving focus. Used for background saves finishing on the review page.

const Ctx = createContext<(msg: string) => void>(() => {});

export function AnnouncerProvider({ children }: { children: ReactNode }) {
  const [text, setText] = useState("");
  const queue = useRef<string[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const announce = useCallback((msg: string) => {
    // several saves can finish within milliseconds: collect them briefly and read them as one message,
    // so none replaces another before it was spoken
    queue.current.push(msg);
    if (timer.current) clearTimeout(timer.current);
    setText("");
    timer.current = setTimeout(() => {
      setText(queue.current.join(" "));
      queue.current = [];
    }, 250);
  }, []);
  return (
    <Ctx.Provider value={announce}>
      {children}
      <div className="vh" role="status" aria-live="polite" aria-atomic="true">
        {text}
      </div>
    </Ctx.Provider>
  );
}

export const useAnnounce = () => useContext(Ctx);
