import { IconChevronLeft, IconChevronRight } from "@tabler/icons-react";
import { FramePreview, type PreviewProps } from "./FramePreview";
import script from "virtual:office";


const src = `<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: blob:; font-src data: blob:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<style>
body{margin:0;background:#eceff2;font:14px system-ui}#content{height:100vh;overflow:auto;overscroll-behavior:contain}
.docx-wrapper{padding:14px!important;width:max-content;min-width:100%;box-sizing:border-box}.docx-wrapper section.docx{margin-bottom:16px!important}
#content>[data-slide-index]:last-child,.sheet:last-child{margin-bottom:0!important}
#content::after{content:"";display:block;height:max(0px,100% - var(--last-sheet,100%))}
.sheet{padding-bottom:18px;width:max-content;min-width:100%;box-sizing:border-box}
.sheet strong{display:inline-block;position:sticky;left:0;padding:9px 12px;color:#35495d}
table{border-spacing:0;background:white;min-width:100%}td{border:solid #dce1e6;border-width:0 1px 1px 0;padding:6px 12px;white-space:pre}
thead{position:sticky;top:0}thead td,tr td:first-child{background:#eef3f5;color:#516474;text-align:center}

</style><div id="content"></div><script>${script}</script>`;


export default function Office({kind,blob,...props}:PreviewProps & {kind:string;blob:Blob}) {
  return <FramePreview {...props} src={src} title={"预览 "+props.reference} open={{kind,blob}}
    toolbar={({current,count,label},go)=><>
      <button disabled={!current} aria-label="上一页" title="上一页 (PageUp)" onClick={()=>go(current-1)}><IconChevronLeft size={16}/></button>
      <span>{kind==="xlsx"?label+" · ":""}{current+1} / {count}</span>
      <button disabled={current+1===count} aria-label="下一页" title="下一页 (PageDown)" onClick={()=>go(current+1)}><IconChevronRight size={16}/></button>
    </>}/>;
}
