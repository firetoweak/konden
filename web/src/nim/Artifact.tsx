import frameScript from "virtual:markup";
import { FramePreview, type PreviewProps } from "./FramePreview";

// This is a local, self-contained artifact. Keep the policy before any authored
// markup so an image, stylesheet, script or fetch cannot initiate a network load.
const prefix = `<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data: blob:; form-action 'none'; base-uri 'none'">
<meta http-equiv="x-dns-prefetch-control" content="off">
<meta name="referrer" content="no-referrer">
<script>${frameScript}</script>`;

export function Artifact({html,name,...props}:PreviewProps & {html:string;name:string}) {
  return <FramePreview {...props} title={"预览 "+name} src={prefix+html} />;
}
