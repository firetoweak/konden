import "@mantine/core/styles.css";
import { MantineProvider } from "@mantine/core";
import { createRoot } from "react-dom/client";
import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <MantineProvider forceColorScheme="light" theme={{ primaryColor: "teal", defaultRadius: "md" }}>
    <App />
  </MantineProvider>,
);
