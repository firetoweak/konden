import { useState } from "react";
import { IconPhoto } from "@tabler/icons-react";
import { ImagePreview } from "./ImagePreview";

export function AttachmentTile({src, name, remote = false}: {
  src: string; name: string; remote?: boolean;
}) {
  const [opened, setOpened] = useState(false);
  return <>
    <button type="button" className={remote ? "external-image" : "image-tile"}
      aria-label={`预览 ${name}`} title={remote ? src : name} onClick={() => setOpened(true)}>
      {remote ? <><IconPhoto/>{name}</> : <img alt={name} src={src}/>}
    </button>
    <ImagePreview name={name} src={src} downloadHref={remote ? undefined : src}
      opened={opened} onClose={() => setOpened(false)}/>
  </>;
}
