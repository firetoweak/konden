import frameScript from "virtual:markup";
import { FramePreview, type PreviewProps } from "./FramePreview";

// Start offline, including automatic previews. Only the user's explicit online
// run can load HTTPS resources. The iframe still has an opaque origin.
function prefix(online: boolean) {
  const remote = online ? " https:" : "";
  return `<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'${remote}; style-src 'unsafe-inline'${remote}; img-src data: blob:${remote}; media-src data: blob:${remote}; font-src data: blob:${remote}; connect-src ${online ? "https:" : "'none'"}; form-action 'none'; base-uri 'none'">
<meta http-equiv="x-dns-prefetch-control" content="off">
<meta name="referrer" content="no-referrer">
<script>${frameScript}</script>`;
}

export function Artifact({html,name,online,...props}:PreviewProps & {html:string;name:string;online:boolean}) {
  return <FramePreview {...props} title={"预览 "+name} src={prefix(online)+html} />;
}
