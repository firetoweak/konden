import { createApi, fetchBaseQuery } from "@reduxjs/toolkit/query/react";

import { z } from "zod";
import { externalSettingsSchema, externalCheckSchema, externalActionSchema, type ExternalAgent, type ExternalSettings } from "./externalContracts";
import { capabilityEnabledSchema, capabilityInventorySchema, mcpCheckSchema, type CapabilityInventory, type McpCheck } from "./capabilities";
import { traceDetailSchema, traceIndexSchema, traceParams, type TraceDetail, type TraceIndex, type TraceScope } from "./traceContracts";

import {
  bindOwner,
  controlNotice,
  groupOutgoingConfirmed,
  outgoingConfirmed,
  type RuntimeState,
} from "../realtime/runtimeSlice";
import {
  proactiveRecordSchema, proactiveRecordsSchema, proactiveConflictSchema,
  eventSubscriptionSchema, eventSubscriptionsSchema, type CreateEventSubscription,
  type EventSubscription, type EventSubscriptions,
  type ProactiveRecord, type ProactiveRecords,
  agentRosterEntrySchema,
  attachmentRefSchema, type AttachmentRef,
  avatarSelectionSchema,
  avatarsSchema,
  type AvatarSelection,
  type Avatars,
  backgroundCommandSchema,
  type BackgroundCommand,
  conversationViewSchema,
  directorySelectionSchema,
  groupSummarySchema,
  groupViewSchema,
  modelSettingsSchema,
  modelCatalogSchema, type ModelCatalog,
  modelCatalogErrorSchema,
  chatGPTAuthorizationStartSchema, chatGPTAuthorizationStatusSchema, type ChatGPTAuthorizationStatus,
  searchConfigSchema, type SearchConfig, searchResultSchema, type SearchResult,
  imageConfigSchema, type ImageConfig, imageCatalogSchema, type ImageCatalog,
  sharedMemorySchema,
  sharedMemoryConflictSchema,
  type SharedMemory,
  personalMemorySchema,
  personalMemoryConflictSchema,
  type PersonalMemory,
  modelTestResultSchema,
  sessionModelSchema,
  inboxItemSchema,
  routineFireSchema,
  routineSchema,
  subtaskObservationSchema,
  subtaskSummarySchema,
  workspaceSchema,
  type AgentRosterEntry,
  type ConversationView,
  type DirectorySelection,
  type GroupSummary,
  type GroupView,
  type ModelConfig,
  type ModelSettings,
  type ModelTestResult,
  type SessionModel,
  type InboxItem,
  type Routine,
  type RoutineFire,
  type SubtaskObservation,
  type SubtaskSummary,
  type Workspace,
} from "./contracts";

type SelectSession = {
  connectionId: string;
  sessionId: string;
};

export function conversationTags(sessionId: string) {
  const marker = sessionId.lastIndexOf("/sub-");
  return [{ type: "Conversation" as const, id: sessionId },
    ...(marker < 0 ? [] : [{ type: "Conversation" as const, id: sessionId.slice(0, marker) }])];
}

type ExternalAction = SelectSession & (
  { action: "instruct"; task: string; text: string }
  | { action: "stop"; task: string }
  | { action: "decide"; request: string; option: string }
);

type SendInput = SelectSession & {
  deliveryId: string;
  text: string;
  artifactRefs: string[];
  interrupt: boolean;
};

type UploadAttachment = SelectSession & {
  file: File;
};

type ResolveControl = SelectSession & {
  requestId: string;
  approved: boolean;
};

export type { AttachmentRef } from "./contracts";

const validationIssue = z.object({ msg: z.string().min(1) }).passthrough();

export function apiErrorDetail(data: unknown): string | undefined {
  const parsed = z.object({
    detail: z.union([z.string().min(1), z.array(validationIssue).min(1)]),
  }).passthrough().safeParse(data);
  if (!parsed.success) {
    return undefined;
  }
  const detail = parsed.data.detail;
  if (typeof detail === "string") {
    return detail;
  }
  return detail.map((item) => item.msg.replace(/^Value error,\s*/, "")).join("\n");
}

// Each delegated session projects all its external tasks from one Journal snapshot.
function childExecutions(view: ConversationView) {
  type ChildTask = Extract<ConversationView["external_tasks"][number], { session_id: string }>;
  const groups = new Map<string, ChildTask[]>();
  for (const task of view.external_tasks) {
    if (task.session_id === undefined) continue;
    const group = groups.get(task.session_id);
    if (group) group.push(task);
    else groups.set(task.session_id, [task]);
  }
  return groups;
}

function mergeConversation(current: ConversationView, incoming: ConversationView): ConversationView {
  const parent = incoming.revision >= current.revision ? incoming : current;
  const children = childExecutions(current);
  for (const [id, tasks] of childExecutions(incoming)) {
    const previous = children.get(id);
    if (!previous || tasks[0].session_revision >= previous[0].session_revision) children.set(id, tasks);
  }
  if (!children.size) return parent;
  return {
    ...parent,
    external_tasks: [
      ...parent.external_tasks.filter((task) => task.session_id === undefined),
      ...Array.from(children.values()).flat(),
    ],
  };
}

async function putConversation(
  dispatch: (action: unknown) => unknown,
  sessionId: string,
  data: ConversationView,
): Promise<void> {
  await dispatch(
    kondenApi.util.upsertQueryData("getConversation", sessionId, data),
  );
}

export const kondenApi = createApi({
  reducerPath: "kondenApi",
  baseQuery: fetchBaseQuery({ baseUrl: "/api" }),
  tagTypes: ["Agents", "Groups", "Inbox", "Workspaces", "Conversation", "ModelSettings", "SessionModel", "Routines", "EventSubscriptions", "SharedMemory", "PersonalMemory", "ProactiveRecords", "Avatars", "ExternalAgents", "Capabilities"],
  endpoints: (build) => ({
    getExternalAgents: build.query<ExternalSettings, void>({
      query: () => "/external-agents",
      transformResponse: (value: unknown) => externalSettingsSchema.parse(value),
      providesTags: ["ExternalAgents"],
    }),
    saveExternalAgents: build.mutation<ExternalSettings, { connectionId: string; settings: ExternalSettings }>({
      query: ({ connectionId, settings }) => ({ url: "/external-agents", method: "PUT", body: { connection_id: connectionId, settings } }),
      transformResponse: (value: unknown) => externalSettingsSchema.parse(value),
      invalidatesTags: ["ExternalAgents"],
    }),
    checkExternalAgent: build.mutation<z.infer<typeof externalCheckSchema>, { connectionId: string; agent: ExternalAgent }>({
      query: ({ connectionId, agent }) => ({ url: "/external-agents/check", method: "POST", body: { connection_id: connectionId, agent } }),
      transformResponse: (value: unknown) => externalCheckSchema.parse(value),
    }),
    actExternal: build.mutation<z.infer<typeof externalActionSchema>, ExternalAction>({
      query: (input) => {
        const marker = input.sessionId.lastIndexOf("/sub-");
        if (marker >= 0) {
          const parent = encodeURIComponent(input.sessionId.slice(0, marker));
          const command = encodeURIComponent(input.sessionId.slice(marker + 5));
          if (input.action === "decide") return {
            url: `/sessions/${parent}/subtasks/${command}/external-requests/${encodeURIComponent(input.request)}/decide`,
            method: "POST", body: { connection_id: input.connectionId, option: input.option },
          };
          if (input.action === "instruct") return {
            url: `/sessions/${parent}/subtasks/${command}/external-tasks/${encodeURIComponent(input.task)}/instruct`,
            method: "POST", body: { connection_id: input.connectionId, text: input.text },
          };
          return {
            url: `/sessions/${parent}/subtasks/${command}/external-tasks/${encodeURIComponent(input.task)}/stop`,
            method: "POST", body: { connection_id: input.connectionId },
          };
        }
        if (input.action === "decide") return {
          url: `/sessions/${encodeURIComponent(input.sessionId)}/external-requests/${encodeURIComponent(input.request)}/decide`,
          method: "POST", body: { connection_id: input.connectionId, option: input.option },
        };
        if (input.action === "instruct") return {
          url: `/sessions/${encodeURIComponent(input.sessionId)}/external-tasks/${encodeURIComponent(input.task)}/instruct`,
          method: "POST", body: { connection_id: input.connectionId, text: input.text },
        };
        return {
          url: `/sessions/${encodeURIComponent(input.sessionId)}/external-tasks/${encodeURIComponent(input.task)}/stop`,
          method: "POST", body: { connection_id: input.connectionId },
        };
      },
      transformResponse: (value: unknown) => externalActionSchema.parse(value),
      invalidatesTags: (_data, _error, input) => [...conversationTags(input.sessionId), "Agents", "Inbox"],
    }),
    getCapabilities: build.query<CapabilityInventory, void>({
      query: () => "/capabilities",
      transformResponse: (value: unknown) => capabilityInventorySchema.parse(value),
      providesTags: ["Capabilities"],
    }),
    testMcpServer: build.mutation<McpCheck, { connectionId: string; id: string }>({
      query: ({ connectionId, id }) => ({
        url: `/capabilities/mcp/${encodeURIComponent(id)}/test`, method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => mcpCheckSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Capabilities"],
    }),
    setCapabilityEnabled: build.mutation<{ enabled: boolean }, {
      connectionId: string; kind: "skills" | "mcp"; id: string; enabled: boolean;
    }>({
      query: ({ connectionId, kind, id, enabled }) => ({
        url: `/capabilities/${kind}/${encodeURIComponent(id)}/enabled`, method: "PUT",
        body: { connection_id: connectionId, enabled },
      }),
      transformResponse: (value: unknown) => capabilityEnabledSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Capabilities"],
    }),
    getSharedMemory: build.query<SharedMemory, void>({
      query: () => "/shared-memory",
      transformResponse: (value: unknown) => sharedMemorySchema.parse(value),
      providesTags: ["SharedMemory"],
    }),
    saveSharedMemory: build.mutation<SharedMemory, { connectionId: string; deliveryId: string; version: number; content: string }>({
      query: ({ connectionId, deliveryId, version, content }) => ({
        url: "/shared-memory", method: "PUT", body: { connection_id: connectionId, delivery_id: deliveryId, version, content },
      }),
      transformResponse: (value: unknown) => sharedMemorySchema.parse(value),
      transformErrorResponse: (response) => response.status === 409
        && typeof response.data === "object" && response.data !== null && "current" in response.data
        ? sharedMemoryConflictSchema.parse(response.data) : response,
      invalidatesTags: ["SharedMemory"],
    }),
    getPersonalMemory: build.query<PersonalMemory, string>({
      query: (sessionId) => `/agents/${encodeURIComponent(sessionId)}/memory`,
      transformResponse: (value: unknown) => personalMemorySchema.parse(value),
      providesTags: (_result, _error, id) => [{ type: "PersonalMemory", id }],
    }),
    savePersonalMemory: build.mutation<PersonalMemory, {
      sessionId: string; connectionId: string; deliveryId: string; version: number; content: string;
    }>({
      query: ({ sessionId, connectionId, deliveryId, version, content }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/memory`, method: "PUT",
        body: { connection_id: connectionId, delivery_id: deliveryId, version, content },
      }),
      transformResponse: (value: unknown) => personalMemorySchema.parse(value),
      transformErrorResponse: (response) => response.status === 409
        && typeof response.data === "object" && response.data !== null && "current" in response.data
        ? personalMemoryConflictSchema.parse(response.data) : response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "PersonalMemory", id: sessionId }],
    }),
    getProactiveRecords: build.query<ProactiveRecords, string>({
      query: (sessionId) => `/agents/${encodeURIComponent(sessionId)}/proactive`,
      transformResponse: (value: unknown) => proactiveRecordsSchema.parse(value),
      providesTags: (_result, _error, id) => [{ type: "ProactiveRecords", id }],
    }),
    saveProactiveRecord: build.mutation<ProactiveRecord, {
      sessionId: string; connectionId: string; deliveryId: string;
      record: "role" | "agenda"; version: string; content: string;
    }>({
      query: ({ sessionId, connectionId, deliveryId, ...change }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/proactive`, method: "PUT",
        body: { connection_id: connectionId, delivery_id: deliveryId, ...change },
      }),
      transformResponse: (value: unknown) => proactiveRecordSchema.parse(value),
      transformErrorResponse: (response) => response.status === 409
        ? proactiveConflictSchema.parse(response.data) : response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "ProactiveRecords", id: sessionId }],
    }),
    getModelSettings: build.query<ModelSettings, void>({
      query: () => "/model-settings",
      transformResponse: (value: unknown) => modelSettingsSchema.parse(value),
      providesTags: ["ModelSettings"],
    }),
    getModelCatalog: build.query<ModelCatalog, string>({
      query: (provider) => `/model-settings/catalog/${encodeURIComponent(provider)}`,
      transformResponse: (value: unknown) => modelCatalogSchema.parse(value),
      transformErrorResponse: (response) => {
        if (response.status !== 400 && response.status !== 502) return response;
        const error = modelCatalogErrorSchema.parse(response.data);
        return error.code ? error : error.detail;
      },
    }),
    startChatGPTAuthorization: build.mutation<{ authorization_id: string }, string>({
      query: (connectionId) => ({
        url: "/model-settings/chatgpt/authorization", method: "POST", body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => chatGPTAuthorizationStartSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
    }),
    getChatGPTAuthorization: build.query<ChatGPTAuthorizationStatus, string>({
      query: (id) => `/model-settings/chatgpt/authorization/${encodeURIComponent(id)}`,
      transformResponse: (value: unknown) => chatGPTAuthorizationStatusSchema.parse(value),
    }),
    getImageConfig: build.query<ImageConfig, void>({
      query: () => "/model-settings/images",
      transformResponse: (value: unknown) => imageConfigSchema.parse(value),
    }),
    getImageCatalog: build.query<ImageCatalog, void>({
      query: () => "/model-settings/images/catalog",
      transformResponse: (value: unknown) => imageCatalogSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400 || response.status === 502
        ? z.object({detail:z.string()}).strict().parse(response.data).detail : response,
    }),
    saveImageConfig: build.mutation<ImageConfig, {connectionId:string; config:ImageConfig}>({
      query: ({connectionId, config}) => ({url:"/model-settings/images",method:"PUT",body:{connection_id:connectionId,config}}),
      transformResponse: (value: unknown) => imageConfigSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400
        ? z.object({detail:z.string()}).strict().parse(response.data).detail : response,
    }),
    getSearchConfig: build.query<SearchConfig, void>({
      query: () => "/model-settings/search",
      transformResponse: (value: unknown) => searchConfigSchema.parse(value),
    }),
    saveSearchConfig: build.mutation<SearchConfig, { connectionId: string; config: SearchConfig }>({
      query: ({ connectionId, config }) => ({url: "/model-settings/search", method: "PUT", body: {connection_id: connectionId, config}}),
      transformResponse: (value: unknown) => searchConfigSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400
        ? z.object({ detail: z.string() }).strict().parse(response.data).detail : response,
    }),
    testSearch: build.mutation<SearchResult, { connectionId: string; config: SearchConfig; query: string }>({
      query: ({ connectionId, config, query }) => ({url: "/model-settings/search/test", method: "POST", body: {connection_id: connectionId, config, query}}),
      transformResponse: (value: unknown) => searchResultSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400 || response.status === 502
        ? z.object({ detail: z.string() }).strict().parse(response.data).detail : response,
    }),
    saveModelSettings: build.mutation<ModelSettings, { connectionId: string; config: ModelConfig }>({
      query: ({ connectionId, config }) => ({
        url: "/model-settings", method: "PUT", body: { connection_id: connectionId, config },
      }),
      transformResponse: (value: unknown) => modelSettingsSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400 || response.status === 409
        ? z.object({ detail: z.string() }).strict().parse(response.data).detail : response,
      invalidatesTags: ["ModelSettings", "SessionModel"],
    }),
    testModel: build.mutation<ModelTestResult, { connectionId: string; model: string; reasoningEffort?: string | null }>({
      query: ({ connectionId, model, reasoningEffort }) => ({
        url: "/model-settings/test", method: "POST", body: { connection_id: connectionId, model, reasoning_effort: reasoningEffort ?? null },
      }),
      transformResponse: (value: unknown) => modelTestResultSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400
        ? z.object({ detail: z.string() }).strict().parse(response.data).detail : response,
    }),
    getSessionModel: build.query<SessionModel, string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}/model`,
      transformResponse: (value: unknown) => sessionModelSchema.parse(value),
      providesTags: (_result, _error, id) => [{ type: "SessionModel", id }],
    }),
    setSessionModel: build.mutation<SessionModel, SelectSession & { model: string; reasoningEffort?: string | null }>({
      query: ({ connectionId, sessionId, model, reasoningEffort }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/model`, method: "PUT",
        body: { connection_id: connectionId, model, reasoning_effort: reasoningEffort ?? null },
      }),
      transformResponse: (value: unknown) => sessionModelSchema.parse(value),
      transformErrorResponse: (response) => response.status === 400
        ? z.object({ detail: z.string() }).strict().parse(response.data).detail : response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "SessionModel", id: sessionId }],
    }),
    getAvatars: build.query<Avatars, void>({
      query: () => "/avatars",
      transformResponse: (value: unknown) => avatarsSchema.parse(value),
      providesTags: ["Avatars"],
    }),
    setAgentAvatar: build.mutation<AvatarSelection | null, SelectSession & { seed: string | null }>({
      query: ({ connectionId, sessionId, seed }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/avatar`, method: "PUT",
        body: { connection_id: connectionId, seed },
      }),
      transformResponse: (value: unknown) => avatarSelectionSchema.nullable().parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: (_result, error) => error === undefined ? ["Avatars"] : [],
    }),
    uploadAgentAvatar: build.mutation<AvatarSelection, UploadAttachment>({
      query: ({ connectionId, sessionId, file }) => {
        const body = new FormData();
        body.append("connection_id", connectionId);
        body.append("file", file);
        return { url: `/agents/${encodeURIComponent(sessionId)}/avatar/image`, method: "POST", body };
      },
      transformResponse: (value: unknown) => avatarSelectionSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: (_result, error) => error === undefined ? ["Avatars"] : [],
    }),
    getAgents: build.query<AgentRosterEntry[], void>({
      query: () => "/agents",
      transformResponse: (value: unknown) =>
        agentRosterEntrySchema.array().parse(value),
      providesTags: ["Agents"],
    }),
    deleteAgent: build.mutation<void, SelectSession>({
      query: ({ connectionId, sessionId }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}`, method: "DELETE", body: { connection_id: connectionId },
      }),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Agents", "Groups", "Inbox", "Conversation", "Routines"],
    }),
    dissolveGroup: build.mutation<void, { connectionId: string; groupId: string }>({
      query: ({ connectionId, groupId }) => ({
        url: `/groups/${encodeURIComponent(groupId)}`, method: "DELETE", body: { connection_id: connectionId },
      }),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Groups"],
    }),
    getGroups: build.query<GroupSummary[], void>({
      query: () => "/groups",
      transformResponse: (value: unknown) => groupSummarySchema.array().parse(value),
      providesTags: ["Groups"],
    }),
    getGroup: build.query<GroupView, string>({
      query: (groupId) => `/groups/${encodeURIComponent(groupId)}`,
      transformResponse: (value: unknown) => groupViewSchema.parse(value),
      providesTags: ["Groups"],
    }),
    createGroup: build.mutation<
      GroupView,
      { connectionId: string; name: string; members: string[]; favorite: boolean }
    >({
      query: ({ connectionId, name, members, favorite }) => ({
        url: "/groups",
        method: "POST",
        body: { connection_id: connectionId, name, members, favorite },
      }),
      transformResponse: (value: unknown) => groupViewSchema.parse(value),
      transformErrorResponse: (response) => {
        if (response.status !== 400 && response.status !== 409 && response.status !== 422 && response.status !== 404) {
          return response;
        }
        return apiErrorDetail(response.data) ?? response;
      },
      invalidatesTags: ["Groups"],
    }),
    setGroupFavorite: build.mutation<void, { connectionId: string; groupId: string; favorite: boolean }>({
      query: ({ connectionId, groupId, favorite }) => ({
        url: `/groups/${encodeURIComponent(groupId)}/favorite`, method: "PUT", body: { connection_id: connectionId, favorite },
      }),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Groups"],
    }),
    postGroupMessage: build.mutation<
      GroupView,
      { connectionId: string; groupId: string; text: string; mention: string[]; deliveryId: string }
    >({
      query: ({ connectionId, groupId, text, mention, deliveryId }) => ({
        url: `/groups/${encodeURIComponent(groupId)}/messages`,
        method: "POST",
        body: { connection_id: connectionId, text, mention, delivery_id: deliveryId },
      }),
      transformResponse: (value: unknown) => groupViewSchema.parse(value),
      transformErrorResponse: (response) => response.status === 422 || response.status === 404
        ? apiErrorDetail(response.data) ?? response : response,
      invalidatesTags: ["Groups"],
      async onQueryStarted(arg, { dispatch, queryFulfilled }) {
        try {
          const { data } = await queryFulfilled;
          await dispatch(kondenApi.util.upsertQueryData("getGroup", arg.groupId, data));
          dispatch(groupOutgoingConfirmed({ groupId: arg.groupId, deliveryId: arg.deliveryId }));
        } catch {
          // 发送失败由群聊界面转为本地失败消息处理
        }
      },
    }),
    getBackgroundCommands: build.query<BackgroundCommand[], string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}/commands`,
      transformResponse: (value: unknown) => backgroundCommandSchema.array().parse(value),
    }),
    stopBackgroundCommand: build.mutation<BackgroundCommand, SelectSession & { commandId: string }>({
      query: ({ sessionId, connectionId, commandId }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/commands/${encodeURIComponent(commandId)}/stop`,
        method: "POST", body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => backgroundCommandSchema.parse(value),
    }),
    getRoutines: build.query<Routine[], string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}/routines`,
      transformResponse: (value: unknown) => routineSchema.array().parse(value),
      providesTags: (_result, _error, id) => [{ type: "Routines", id }],
    }),
    getEventSubscriptions: build.query<EventSubscriptions, string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}/events`,
      transformResponse: (value: unknown) => eventSubscriptionsSchema.parse(value),
      providesTags: (_result, _error, id) => [{ type: "EventSubscriptions", id }],
    }),
    refreshEventSources: build.mutation<EventSubscriptions, string>({
      query: (sessionId) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/events`, params: { refresh: true },
      }),
      transformResponse: (value: unknown) => eventSubscriptionsSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      async onQueryStarted(sessionId, { dispatch, queryFulfilled }) {
        const result = await queryFulfilled.catch(() => null);
        if (result !== null) await dispatch(kondenApi.util.upsertQueryData("getEventSubscriptions", sessionId, result.data));
      },
    }),
    createEventSubscription: build.mutation<EventSubscription, SelectSession & CreateEventSubscription>({
      query: ({ sessionId, connectionId, ...subscription }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/events`, method: "POST",
        body: { connection_id: connectionId, ...subscription },
      }),
      transformResponse: (value: unknown) => eventSubscriptionSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "EventSubscriptions", id: sessionId }],
    }),
    setEventSubscriptionState: build.mutation<
      EventSubscription, SelectSession & { subscriptionId: string; action: "pause" | "resume" | "cancel" }
    >({
      query: ({ sessionId, connectionId, subscriptionId, action }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/events/${encodeURIComponent(subscriptionId)}/state`,
        method: "POST", body: { connection_id: connectionId, action },
      }),
      transformResponse: (value: unknown) => eventSubscriptionSchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "EventSubscriptions", id: sessionId }],
    }),
    getRoutineFires: build.query<RoutineFire[], { sessionId: string; routineId: string }>({
      query: ({ sessionId, routineId }) =>
        `/sessions/${encodeURIComponent(sessionId)}/routines/${encodeURIComponent(routineId)}/fires`,
      transformResponse: (value: unknown) => routineFireSchema.array().parse(value),
      providesTags: (_result, _error, { sessionId }) => [{ type: "Routines", id: sessionId }],
    }),
    setRoutineState: build.mutation<
      Routine[],
      SelectSession & { routineId: string; state: "active" | "paused_by_user" | "deleted" }
    >({
      query: ({ connectionId, sessionId, routineId, state }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/routines/${encodeURIComponent(routineId)}/state`,
        method: "PUT",
        body: { connection_id: connectionId, state },
      }),
      transformResponse: (value: unknown) => routineSchema.array().parse(value),
      transformErrorResponse: (response) => response.status === 404 || response.status === 409
        ? apiErrorDetail(response.data) ?? response : response,
      invalidatesTags: (_result, _error, { sessionId }) => [{ type: "Routines", id: sessionId }],
    }),
    getInbox: build.query<InboxItem[], void>({
      query: () => "/inbox",
      transformResponse: (value: unknown) => inboxItemSchema.array().parse(value),
      providesTags: ["Inbox"],
    }),
    answerAbsence: build.mutation<unknown, { connectionId: string; sessionId: string; action: "continue" | "stop" }>({
      query: ({ connectionId, sessionId, action }) => ({
        url: "/inbox/absence",
        method: "POST",
        body: { connection_id: connectionId, session_id: sessionId, action },
      }),
      invalidatesTags: ["Inbox", "Routines", "EventSubscriptions"],
    }),
    createAgent: build.mutation<
      AgentRosterEntry,
      { connectionId: string; path: string | null; name: string; model?: string }
    >({
      query: ({ connectionId, path, name, model }) => ({
        url: "/agents",
        method: "POST",
        body: { connection_id: connectionId, path, name, model },
      }),
      transformResponse: (value: unknown) => agentRosterEntrySchema.parse(value),
      transformErrorResponse: (response) => {
        if (response.status !== 400 && response.status !== 409 && response.status !== 422 && response.status !== 404) {
          return response;
        }
        return apiErrorDetail(response.data) ?? response;
      },
      invalidatesTags: ["Agents", "Workspaces"],
      async onQueryStarted(_arg, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        dispatch(bindOwner(data.session_id));
      },
    }),
    renameAgent: build.mutation<AgentRosterEntry, { connectionId: string; sessionId: string; name: string }>({
      query: ({ connectionId, sessionId, name }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/name`,
        method: "PUT",
        body: { connection_id: connectionId, name },
      }),
      transformResponse: (value: unknown) => agentRosterEntrySchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Agents", "Groups", "Inbox", "Conversation"],
    }),
    linkProject: build.mutation<
      AgentRosterEntry,
      { connectionId: string; sessionId: string; workspaceId: string | null; path: string | null }
    >({
      query: ({ connectionId, sessionId, workspaceId, path }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/projects`,
        method: "POST",
        body: { connection_id: connectionId, workspace_id: workspaceId, path },
      }),
      transformResponse: (value: unknown) => agentRosterEntrySchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Agents", "Workspaces"],
    }),
    unlinkProject: build.mutation<AgentRosterEntry, { connectionId: string; sessionId: string; name: string }>({
      query: ({ connectionId, sessionId, name }) => ({
        url: `/agents/${encodeURIComponent(sessionId)}/projects/${encodeURIComponent(name)}/unlink`,
        method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => agentRosterEntrySchema.parse(value),
      transformErrorResponse: (response) => apiErrorDetail(response.data) ?? response,
      invalidatesTags: ["Agents"],
    }),
    getWorkspaces: build.query<Workspace[], void>({
      query: () => "/workspaces",
      transformResponse: (value: unknown) =>
        workspaceSchema.array().parse(value),
      providesTags: ["Workspaces"],
    }),
    selectWorkspaceDirectory: build.mutation<DirectorySelection, void>({
      query: () => ({ url: "/workspaces/select-directory", method: "POST" }),
      transformResponse: (value: unknown) => directorySelectionSchema.parse(value),
      transformErrorResponse: (response) =>
        response.status === 503
          ? z.object({ detail: z.string().min(1) }).strict().parse(response.data).detail
          : response,
    }),
    selectLocalFile: build.mutation<{ file: AttachmentRef | null }, SelectSession>({
      query: ({ connectionId, sessionId }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/attachments/select`,
        method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => z.object({ file: attachmentRefSchema.nullable() }).strict().parse(value),
      transformErrorResponse: (response) =>
        response.status === 503
          ? z.object({ detail: z.string().min(1) }).strict().parse(response.data).detail
          : response,
    }),
    getConversation: build.query<ConversationView, string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}`,
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      merge: mergeConversation,
      providesTags: (_result, _error, sessionId) => [
        { type: "Conversation", id: sessionId },
      ],
    }),
    getExecutionTrace: build.query<TraceIndex, TraceScope>({
      query: ({ sessionId, branch }) => ({ url: `/sessions/${encodeURIComponent(sessionId)}/trace`, params: traceParams(branch) }),
      transformResponse: (value: unknown) => traceIndexSchema.parse(value),
      providesTags: (result, _error, { sessionId }) => [
        { type: "Conversation", id: sessionId },
        ...(result === undefined || result.session_id === sessionId ? [] : [{ type: "Conversation" as const, id: result.session_id }]),
      ],
    }),
    getExecutionTraceDetail: build.query<TraceDetail, TraceScope & { entry: string; observedSession: string }>({
      query: ({ sessionId, branch, entry }) => ({ url: `/sessions/${encodeURIComponent(sessionId)}/trace/detail`, params: traceParams(branch, entry) }),
      transformResponse: (value: unknown) => traceDetailSchema.parse(value),
      keepUnusedDataFor: 0,
      providesTags: (_result, _error, { observedSession, entry }) =>
        entry.startsWith("tool:") ? [{ type: "Conversation", id: observedSession }] : [],
    }),
    getSubtasks: build.query<SubtaskSummary[], string>({
      query: (sessionId) => `/sessions/${encodeURIComponent(sessionId)}/subtasks`,
      transformResponse: (value: unknown) => subtaskSummarySchema.array().parse(value),
      providesTags: (result, _error, sessionId) => [
        { type: "Conversation", id: sessionId },
        ...(result ?? []).map((child) => ({ type: "Conversation" as const, id: child.child_session_id })),
      ],
    }),
    observeSubtask: build.query<SubtaskObservation, { parentSessionId: string; commandId: string }>({
      query: ({ parentSessionId, commandId }) =>
        `/sessions/${encodeURIComponent(parentSessionId)}/subtasks/${encodeURIComponent(commandId)}`,
      transformResponse: (value: unknown) => subtaskObservationSchema.parse(value),
      providesTags: (result, _error, { parentSessionId }) => [
        { type: "Conversation", id: parentSessionId },
        ...(result === undefined ? [] : [{ type: "Conversation" as const, id: result.session_id }]),
      ],
    }),
    sendSubtaskInput: build.mutation<ConversationView, { parentSessionId: string; commandId: string; connectionId: string; deliveryId: string; text: string }>({
      query: ({ parentSessionId, commandId, connectionId, deliveryId, text }) => ({
        url: `/sessions/${encodeURIComponent(parentSessionId)}/subtasks/${encodeURIComponent(commandId)}/inputs`,
        method: "POST", body: { connection_id: connectionId, delivery_id: deliveryId, text },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      invalidatesTags: (result, _error, { parentSessionId }) => [
        { type: "Conversation", id: parentSessionId },
        ...(result === undefined ? [] : [{ type: "Conversation" as const, id: result.session_id }]),
      ],
    }),
    selectSession: build.mutation<ConversationView, SelectSession>({
      query: ({ connectionId, sessionId }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/select`,
        method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      async onQueryStarted(arg, { dispatch, getState, queryFulfilled }) {
        const { data } = await queryFulfilled;
        const { runtime } = getState() as unknown as { runtime: RuntimeState };
        if (runtime.connectionId === arg.connectionId && runtime.viewingSessionId === arg.sessionId) {
          dispatch(bindOwner(arg.sessionId));
        }
        putConversation(dispatch, arg.sessionId, data);
      },
    }),
    sendInput: build.mutation<ConversationView, SendInput>({
      query: ({ connectionId, sessionId, deliveryId, text, artifactRefs, interrupt }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/inputs`,
        method: "POST",
        body: {
          connection_id: connectionId,
          delivery_id: deliveryId,
          text,
          artifact_refs: artifactRefs,
          interrupt,
        },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      async onQueryStarted(arg, { dispatch, queryFulfilled }) {
        try {
          const { data } = await queryFulfilled;
          await putConversation(dispatch, arg.sessionId, data);
          dispatch(outgoingConfirmed({ sessionId: arg.sessionId, deliveryId: arg.deliveryId }));
        } catch {
          // 发送失败由对话界面转为本地失败消息处理
        }
      },
    }),
    answerClarification: build.mutation<ConversationView, SelectSession & { questionId: string; text: string }>({
      query: ({ sessionId, questionId, connectionId, text }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/clarifications/${encodeURIComponent(questionId)}/answer`,
        method: "PUT",
        body: { connection_id: connectionId, text },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      onQueryStarted({ sessionId }, { dispatch, queryFulfilled }) {
        return queryFulfilled.then(
          ({ data }) => putConversation(dispatch, sessionId, data),
          () => { dispatch(kondenApi.util.invalidateTags([{ type: "Conversation", id: sessionId }])); },
        );
      },
    }),
    uploadAttachment: build.mutation<AttachmentRef, UploadAttachment>({
      query: ({ connectionId, sessionId, file }) => {
        const body = new FormData();
        body.append("connection_id", connectionId);
        body.append("file", file);
        return {
          url: `/sessions/${encodeURIComponent(sessionId)}/attachments`,
          method: "POST",
          body,
        };
      },
      transformResponse: (value: unknown) => attachmentRefSchema.parse(value),
    }),
    cancelTurn: build.mutation<ConversationView, SelectSession>({
      query: ({ connectionId, sessionId }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/cancel`,
        method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      async onQueryStarted(arg, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        putConversation(dispatch, arg.sessionId, data);
      },
    }),
    resolveControl: build.mutation<ConversationView, ResolveControl>({
      query: ({ connectionId, sessionId, requestId, approved }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/control`,
        method: "POST",
        body: { connection_id: connectionId, request_id: requestId, approved },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      invalidatesTags: ["Agents", "Inbox"],
      async onQueryStarted(arg, { dispatch, queryFulfilled }) {
        const result = await queryFulfilled.catch(() => null);
        if (result === null) return;
        const { data } = result;
        await putConversation(dispatch, arg.sessionId, data);
        dispatch(
          controlNotice({
            sessionId: arg.sessionId,
            message: data.session.control_message,
          }),
        );
      },
    }),
    retryTurn: build.mutation<ConversationView, SelectSession>({
      query: ({ connectionId, sessionId }) => ({
        url: `/sessions/${encodeURIComponent(sessionId)}/retry`,
        method: "POST",
        body: { connection_id: connectionId },
      }),
      transformResponse: (value: unknown) => conversationViewSchema.parse(value),
      invalidatesTags: ["Inbox"],
      async onQueryStarted(arg, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        putConversation(dispatch, arg.sessionId, data);
      },
    }),
  }),
});

export const {
  useGetExternalAgentsQuery,
  useSaveExternalAgentsMutation,
  useCheckExternalAgentMutation,
  useActExternalMutation,
  useGetCapabilitiesQuery,
  useTestMcpServerMutation,
  useSetCapabilityEnabledMutation,
  useGetBackgroundCommandsQuery,
  useStopBackgroundCommandMutation,
  useGetRoutinesQuery,
  useGetEventSubscriptionsQuery,
  useRefreshEventSourcesMutation,
  useCreateEventSubscriptionMutation,
  useSetEventSubscriptionStateMutation,
  useGetRoutineFiresQuery,
  useSetRoutineStateMutation,
  useLinkProjectMutation,
  useUnlinkProjectMutation,
  useGetModelSettingsQuery,
  useGetChatGPTAuthorizationQuery,
  useStartChatGPTAuthorizationMutation,
  useGetSharedMemoryQuery,
  useSaveSharedMemoryMutation,
  useGetProactiveRecordsQuery,
  useSaveProactiveRecordMutation,
  useGetPersonalMemoryQuery,
  useSavePersonalMemoryMutation,
  useSaveModelSettingsMutation,
  useGetModelCatalogQuery,
  useTestModelMutation,
  useGetSessionModelQuery,
  useSetSessionModelMutation,
  useSelectWorkspaceDirectoryMutation,
  useSelectLocalFileMutation,
  useGetAgentsQuery,
  useGetAvatarsQuery,
  useSetAgentAvatarMutation,
  useUploadAgentAvatarMutation,
  useDeleteAgentMutation,
  useDissolveGroupMutation,
  useCreateAgentMutation,
  useRenameAgentMutation,
  useGetInboxQuery,
  useAnswerAbsenceMutation,
  useGetGroupsQuery,
  useGetGroupQuery,
  useCreateGroupMutation,
  useSetGroupFavoriteMutation,
  usePostGroupMessageMutation,
  useGetWorkspacesQuery,
  useGetConversationQuery,
  useGetExecutionTraceQuery,
  useGetExecutionTraceDetailQuery,
  useGetSubtasksQuery,
  useObserveSubtaskQuery,
  useSendSubtaskInputMutation,
  useSelectSessionMutation,
  useSendInputMutation,
  useAnswerClarificationMutation,
  useUploadAttachmentMutation,
  useCancelTurnMutation,
  useResolveControlMutation,
  useRetryTurnMutation,
} = kondenApi;
