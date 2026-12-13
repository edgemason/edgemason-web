import type { Metadata } from "next";
import { ClerkProvider } from "@clerk/nextjs";
import { Roboto } from "next/font/google";

import { Nav } from "@/components/nav";
import "./globals.css";

const roboto = Roboto({
  subsets: ["latin"],
  weight: ["400", "500", "700"],
  display: "swap",
  variable: "--font-roboto",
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
          fontFamily: "var(--font-roboto)",
          colorBackground: "#FFFFFF",
          colorForeground: "#1F1F1F",
          colorPrimary: "#0B57D0",
          colorNeutral: "#1F1F1F",
          colorInput: "#FFFFFF",
          colorInputForeground: "#1F1F1F",
          borderRadius: "0.75rem",
        },
      }}
    >
      <html lang="en" className={roboto.variable}>
        {/* Extensions such as Grammarly add attributes to <body> before React loads. */}
        <body suppressHydrationWarning className="min-h-screen bg-paper text-ink antialiased">
          <Nav />
          <main className="mx-auto max-w-[1040px] px-4 py-8 sm:px-6">{children}</main>
        </body>
      </html>
    </ClerkProvider>
  );
}
