import type { Metadata } from "next";
import { Suspense } from "react";
import { AutoView } from "@/components/AutoView";

export const metadata: Metadata = { title: "Automatic duplicates" };

export default function Page() {
  return (
    <Suspense fallback={<p aria-busy="true">Loading…</p>}>
      <AutoView />
    </Suspense>
  );
}
