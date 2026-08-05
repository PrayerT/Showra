import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import "./a11y.css";
import { ShowraProvider } from "./api";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ShowraProvider>
      <App />
    </ShowraProvider>
  </StrictMode>,
);
