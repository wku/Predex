import { Routes, Route, Navigate, NavLink, Outlet } from "react-router-dom";
import { ConnectButton } from "@rainbow-me/rainbowkit";
import { MarketsPage } from "./pages/MarketsPage";
import { MarketDetailPage } from "./pages/MarketDetailPage";
import { PortfolioPage } from "./pages/PortfolioPage";
import { AdminPage } from "./pages/AdminPage";

function Layout() {
  return (
    <>
      <header>
        <div className="container">
          <div>
            <h2 style={{ margin: 0, display: "inline-block", marginRight: "2rem" }}>
              CTF CLOB
            </h2>
            <nav style={{ display: "inline-block" }}>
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
    </>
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
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
