import "@mantine/core/styles.css";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AgentView } from "./features/document/AgentView";

const agentPreview = window.workBrowser && new URLSearchParams(location.search).get("workspace-agent") === "1";
createRoot(document.getElementById("root")!).render(agentPreview ? <AgentView/> : <App/>);
