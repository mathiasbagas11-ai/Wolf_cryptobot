import { Inter, JetBrains_Mono } from "next/font/google";
import Link from "next/link";
import "./globals.css";
import Nav from "./Nav";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-sans",
  display: "swap",
});

const mono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-mono",
  display: "swap",
});

export const metadata = {
  title: "Wolf — Paper Trading Journal",
  description: "Paper ledger, sinyal aktif, dan uji forward strategi v2 Wolf cryptobot",
};

export const viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#090b0f",
};

export default function RootLayout({ children }) {
  return (
    <html lang="id" className={`${inter.variable} ${mono.variable}`}>
      <body>
        <header className="topbar">
          <div className="topbar-inner">
            <Link href="/" className="brand" aria-label="Wolf journal — Overview">
              <svg
                className="brand-mark"
                width="20"
                height="20"
                viewBox="0 0 24 24"
                fill="none"
                aria-hidden="true"
              >
                <path
                  d="M4 17L8.5 7L12 12.5L15.5 7L20 17"
                  stroke="currentColor"
                  strokeWidth="1.9"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <path
                  d="M6.5 19.5H17.5"
                  stroke="#2dd496"
                  strokeWidth="1.9"
                  strokeLinecap="round"
                />
              </svg>
              <span className="brand-name">Wolf</span>
              <span className="brand-sub">journal</span>
            </Link>
            <Nav />
            <span className="env-tag">PAPER ONLY</span>
          </div>
        </header>
        <main className="shell">{children}</main>
        <footer>
          <div className="footer-inner">
            Paper ledger — bot ini tidak pernah menaruh order · Bukan saran investasi
          </div>
        </footer>
      </body>
    </html>
  );
}
