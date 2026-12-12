import { HashRouter, Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth";
import Home from "./pages/Home";
import Import from "./pages/Import";
import Master from "./pages/Master";
import Login from "./pages/Login";
import NewPO from "./pages/NewPO";
import PODetail from "./pages/PODetail";
import POList from "./pages/POList";
import { ReceiveForm, ReceiveList } from "./pages/Receive";

function Shell() {
  const { me, loading, signOut } = useAuth();
  if (loading) return <p className="center">Loading…</p>;
  if (!me) return <Login />;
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
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </>
  );
}

export default function App() {
  return <AuthProvider><HashRouter><Shell /></HashRouter></AuthProvider>;
}
