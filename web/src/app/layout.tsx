import type { Metadata } from "next";
import { ClerkProvider } from "@clerk/nextjs";
import { IBM_Plex_Mono, IBM_Plex_Sans, Space_Grotesk } from "next/font/google";

import { Nav } from "@/components/nav";
import "./globals.css";

const plexSans = IBM_Plex_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  display: "swap",
  variable: "--font-plex-sans",
});

const spaceGrotesk = Space_Grotesk({
  subsets: ["latin"],
  weight: ["500", "600"],
  display: "swap",
  variable: "--font-space-grotesk",
});

const plexMono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  display: "swap",
  variable: "--font-plex-mono",
});

export const metadata: Metadata = {
  title: "EdgeMason",
  description: "Precision on-device quantization measurement instrument",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <ClerkProvider
      afterSignOutUrl="/welcome"
      appearance={{
        variables: {
          fontFamily: "var(--font-plex-sans)",
          colorBackground: "#EEF0EC",
          colorForeground: "#0D0F10",
          colorPrimary: "#1F7A53",
          colorNeutral: "#0D0F10",
          colorInput: "#FBFCFA",
          colorInputForeground: "#0D0F10",
          borderRadius: "0.75rem",
        },
      }}
    >
      <html
        lang="en"
        className={`${plexSans.variable} ${spaceGrotesk.variable} ${plexMono.variable}`}
      >
        {/* Extensions such as Grammarly add attributes to <body> before React loads. */}
        <body suppressHydrationWarning className="min-h-screen bg-paper text-ink antialiased">
          <Nav />
          {children}
          <footer className="site-footer">
            <div className="row">
              <p>EdgeMason</p>
              <p>Precision on-device quantization measurement instrument</p>
            </div>
          </footer>
        </body>
      </html>
    </ClerkProvider>
  );
}
