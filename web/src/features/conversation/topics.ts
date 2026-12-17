import {excerpt, type Message, type TimedReply} from "../../ConversationRail";

export type Topic = {
  id: string;
  title: string;
  messages: Message[];
  latest: TimedReply;
};

// A late reply changes the preview, never the parent of the next turn.
export function collectTopics(messages: Record<string, Message>) {
  const topics = new Map<string, Topic>();
  for (const message of Object.values(messages)) {
    const id = message.topic;
    let topic = topics.get(id);
    if (!topic) {
      const root = messages[id];
      const title = (root.topicAnchor && messages[root.topicAnchor].bookmarkTitle) || excerpt(root);
      topic = {id, title, messages: [], latest: message};
      topics.set(id, topic);
    }
    topic.messages.push(message);
    const last = message.updates.at(-1) ?? message;
    if (last.sequence > topic.latest.sequence) topic.latest = last;
  }
  return topics;
}
