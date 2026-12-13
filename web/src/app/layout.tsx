import type { Metadata } from "next";
import { ClerkProvider } from "@clerk/nextjs";
import { IBM_Plex_Mono } from "next/font/google";

import { Nav } from "@/components/nav";
import "./globals.css";

const plexMono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500", "700"],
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
      appearance={{
        variables: {
          fontFamily: "var(--font-plex-mono)",
          colorBackground: "#F3F0E8",
          colorForeground: "#15181D",
          colorPrimary: "#D43F2E",
          colorNeutral: "#15181D",
          colorInput: "#F3F0E8",
          colorInputForeground: "#15181D",
          borderRadius: "0",
        },
      }}
    >
      <html lang="en" className={plexMono.variable}>
        <body className="min-h-screen bg-paper text-ink antialiased">
          <Nav />
          <main className="mx-auto max-w-[920px] px-4 py-8 sm:px-6">{children}</main>
        </body>
      </html>
    </ClerkProvider>
  );
}
