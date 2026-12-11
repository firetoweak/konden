import { Modal, UnstyledButton } from "@mantine/core";
import { IconArrowDownLeft, IconArrowUpRight } from "@tabler/icons-react";
import { useState } from "react";
import { useParams } from "react-router-dom";

import { BotAvatar, useIdentityColor } from "./ChatPresentation";
import { formatMessageTime } from "./messageTime";
import type { TimelineCommunication } from "./timelineTurns";
import { MarkdownMessage } from "./MarkdownMessage";

export function PrivateMessageNotice({ communication, agentName, selfSessionId }: {
  communication: TimelineCommunication; agentName: string; selfSessionId?: string;
}) {
  const [opened, setOpened] = useState(false);
  const identityColor = useIdentityColor();
  const { sessionId: routeSessionId } = useParams();
  const sessionId = selfSessionId ?? routeSessionId;
  const { message, messages, bidirectional } = communication;
  const identity = <><BotAvatar name={message.peer} sessionId={message.peerSessionId} /><span>{message.peer}</span></>;
  const direction = message.direction === "sent" ? "已发消息给" : "消息来自";
  const DirectionIcon = message.direction === "sent" ? IconArrowUpRight : IconArrowDownLeft;
  const time = formatMessageTime(message.occurredAt);
  const label = bidirectional ? `与 ${message.peer} 的私聊` : `${direction} ${message.peer}`;
  const title = `${label} · ${time.full}`;
  const directionIcon = !bidirectional && <span className="private-message-direction" role="img" aria-label={direction}><DirectionIcon aria-hidden="true" size={17} /></span>;
  return <>
    <div className="private-message-notice" title={title}>
      {directionIcon}
      <UnstyledButton className="private-message-peer private-message-trigger" data-identity={identityColor(message.peer, message.peerSessionId)}
        aria-label={bidirectional ? `查看${label}` : `${label}，查看私聊`} aria-haspopup="dialog" onClick={() => setOpened(true)}>
        {identity}
      </UnstyledButton>
    </div>
    <Modal.Root opened={opened} onClose={() => setOpened(false)} size={680} padding={0}
      centered radius="lg" zIndex={300} className="private-message-modal">
      <Modal.Overlay />
      <Modal.Content aria-label={`与 ${message.peer} 的私聊`}>
        <Modal.CloseButton className="private-message-close" aria-label="关闭私聊" />
        <Modal.Body>
          <div className="private-message-transcript">
            {messages.map((item) => {
              const author = item.direction === "sent" ? agentName : item.peer;
              const recipient = item.direction === "sent" ? item.peer : agentName;
              const itemTime = formatMessageTime(item.occurredAt);
              return <article className="private-message-entry" key={item.key} data-direction={item.direction}
                aria-label={`${author} 发给 ${recipient} 的私信`}>
                <header className="private-message-entry-meta">
                  <BotAvatar name={author} sessionId={item.direction === "sent" ? sessionId : item.peerSessionId} />
                  <span data-identity={identityColor(author, item.direction === "sent" ? sessionId : item.peerSessionId)}>{author}</span>
                  <time dateTime={item.occurredAt} title={itemTime.full}>{itemTime.short}</time>
                </header>
                <div className="private-message-entry-body"><MarkdownMessage content={item.text} streaming={false} /></div>
              </article>;
            })}
          </div>
        </Modal.Body>
      </Modal.Content>
    </Modal.Root>
  </>;

}
