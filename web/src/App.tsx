import { Routes, Route, Navigate, NavLink, Outlet, Link } from "react-router-dom";
import { ConnectButton } from "@rainbow-me/rainbowkit";
import { MarketsPage } from "./pages/MarketsPage";
import { MarketDetailPage } from "./pages/MarketDetailPage";
import { PortfolioPage } from "./pages/PortfolioPage";
import { AdminPage } from "./pages/AdminPage";
import { AboutPage } from "./pages/AboutPage";
import { TermsPage } from "./pages/TermsPage";
import { PrivacyPage } from "./pages/PrivacyPage";

function Layout() {
  const year = new Date().getFullYear();
  return (
    <div className="app-shell">
      <header>
        <div className="container">
          <div className="brand-row">
            <NavLink to="/" end className="brand">
              <span className="brand-mark" aria-hidden />
              <span className="brand-name">Predex</span>
            </NavLink>
            <nav>
              <NavLink to="/" end>
                Markets
              </NavLink>
              <NavLink to="/portfolio">Portfolio</NavLink>
              <NavLink to="/admin">Admin</NavLink>
            </nav>
          </div>
          <ConnectButton />
        </div>
      </header>
      <main>
        <div className="container">
          <Outlet />
        </div>
      </main>
      <footer className="site-footer">
        <div className="container">
          <span>© {year} Predex. Prediction markets on Arbitrum.</span>
          <div className="footer-links">
            <Link to="/about">About</Link>
            <Link to="/terms">Terms</Link>
            <Link to="/privacy">Privacy</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/" element={<Layout />}>
        <Route index element={<MarketsPage />} />
        <Route path="markets/:marketId" element={<MarketDetailPage />} />
        <Route path="portfolio" element={<PortfolioPage />} />
        <Route path="admin" element={<AdminPage />} />
        <Route path="about" element={<AboutPage />} />
        <Route path="terms" element={<TermsPage />} />
        <Route path="privacy" element={<PrivacyPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
