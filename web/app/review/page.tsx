import type { Metadata } from "next";
import { Suspense } from "react";
import { ReviewView } from "@/components/ReviewView";

export const metadata: Metadata = { title: "Review look-alikes" };

export default function Page() {
  return (
    <Suspense fallback={<p aria-busy="true">Loading…</p>}>
      <ReviewView />
    </Suspense>
  );
}
