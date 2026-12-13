import { HashRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth";
import ForgotPassword from "./pages/ForgotPassword";
import Home from "./pages/Home";
import Import from "./pages/Import";
import Master from "./pages/Master";
import Login from "./pages/Login";
import NewPO from "./pages/NewPO";
import PODetail from "./pages/PODetail";
import POList from "./pages/POList";
import { ReceiveForm, ReceiveList } from "./pages/Receive";
import ResetPassword from "./pages/ResetPassword";
import NewSO from "./pages/NewSO";
import SODetail from "./pages/SODetail";
import SOList from "./pages/SOList";

function Shell() {
  const { me, loading, signOut } = useAuth();
  const { pathname } = useLocation();
  if (pathname === "/reset-password") return <ResetPassword />;   // the link in the reset email, signed in or not
  if (loading) return <p className="center">Loading…</p>;
  if (!me) return (
    <Routes>
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route path="*" element={<Login />} />
    </Routes>
  );
  return (
    <>
      <header><b>{me.company}</b><span>{me.email}</span><button onClick={signOut}>Sign out</button></header>
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/receive" element={<ReceiveList />} />
          <Route path="/receive/:id" element={<ReceiveForm />} />
          <Route path="/master" element={<Master />} />
          <Route path="/import" element={<Import />} />
          <Route path="/purchase" element={<POList />} />
          <Route path="/purchase/new" element={<NewPO />} />
          <Route path="/purchase/:id" element={<PODetail />} />
          <Route path="/sales" element={<SOList />} />
          <Route path="/sales/new" element={<NewSO />} />
          <Route path="/sales/:id" element={<SODetail />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </>
  );
}

export default function App() {
  return <AuthProvider><HashRouter><Shell /></HashRouter></AuthProvider>;
}
