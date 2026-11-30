import { createRoot } from "react-dom/client";
import { HashRouter, Route, Routes } from "react-router-dom";
import App from "./App";
import { CharacterApp } from "./views/CharacterApp";
import "./index.css";

const container = document.getElementById("root");
if (!container) throw new Error("Root element not found");

createRoot(container).render(
  <HashRouter>
    <Routes>
      <Route path="/character" element={<CharacterApp />} />
      <Route path="*" element={<App />} />
    </Routes>
  </HashRouter>,
);
