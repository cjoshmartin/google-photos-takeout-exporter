import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import { AnnouncerProvider } from "@/components/Announcer";
import { Header } from "@/components/Header";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "Takeout import", template: "%s · Takeout import" },
  description: "Progress and duplicate review for the Google Photos Takeout import",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f6f7f9" },
    { media: "(prefers-color-scheme: dark)", color: "#14171c" },
  ],
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a className="skip" href="#main">
          Skip to content
        </a>
        <AnnouncerProvider>
          <Header />
          <main id="main" tabIndex={-1}>
            {children}
          </main>
        </AnnouncerProvider>
      </body>
    </html>
  );
}
