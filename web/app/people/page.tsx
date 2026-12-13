import type { Metadata } from "next";
import { PeopleView } from "@/components/PeopleView";

export const metadata: Metadata = { title: "Name people" };

export default function Page() {
  return <PeopleView />;
}
