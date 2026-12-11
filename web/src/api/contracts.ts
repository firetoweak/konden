import { z } from "zod";
import { externalTaskSchema } from "./externalContracts";

export const proactiveRecordSchema = z.object({
  path: z.string(), version: z.string(), content: z.string(),
}).strict();
export type ProactiveRecord = z.infer<typeof proactiveRecordSchema>;
export const proactiveRecordsSchema = z.object({
  role: proactiveRecordSchema, agenda: proactiveRecordSchema, notes_directory: z.string(),
}).strict();
export type ProactiveRecords = z.infer<typeof proactiveRecordsSchema>;
export const proactiveConflictSchema = z.object({ detail: z.string(), current: proactiveRecordSchema }).strict();

const memorySchema = z.object({
  version: z.number().int().nonnegative(),
  content: z.string(),
  updated_by: z.string().nullable(),
}).strict();
export type WorkingMemory = z.infer<typeof memorySchema>;
export const memoryConflictSchema = z.object({ detail: z.string(), current: memorySchema }).strict();
export const sharedMemorySchema = memorySchema.extend({
  content: z.string().refine((value) => Array.from(value).length <= 500),
});
export type SharedMemory = z.infer<typeof sharedMemorySchema>;
export const sharedMemoryConflictSchema = z.object({ detail: z.string(), current: sharedMemorySchema }).strict();
export const personalMemorySchema = memorySchema.extend({
  content: z.string().refine((value) => Array.from(value).length <= 200),
});
export type PersonalMemory = z.infer<typeof personalMemorySchema>;
export const personalMemoryConflictSchema = z.object({ detail: z.string(), current: personalMemorySchema }).strict();

const controlApprovalSchema = z
  .object({
    request_id: z.string().min(1),
    summary: z.string().min(1),
    risk: z.string().min(1),
  })
  .strict();

export const inboxItemSchema = z.discriminatedUnion("kind", [
  z.object({
    kind: z.literal("control"),
    session_id: z.string().min(1),
    workspace_id: z.string().min(1).nullable(),
    label: z.string().min(1),
    request_id: z.string().min(1),
    summary: z.string().min(1),
    risk: z.string().min(1),
  }).strict(),
  z.object({
    kind: z.literal("limit"),
    session_id: z.string().min(1),
    workspace_id: z.string().min(1).nullable(),
    label: z.string().min(1),
    event_id: z.string().min(1),
    recipient: z.string().min(1),
    text: z.string().min(1),
  }).strict(),
  z.object({
    kind: z.literal("absence"),
    session_id: z.string().min(1),
    workspace_id: z.string().min(1).nullable(),
    label: z.string().min(1),
    phase: z.enum(["asked", "paused"]),
    summary: z.string().min(1),
  }).strict(),
]);

export type InboxItem = z.infer<typeof inboxItemSchema>;

const sessionViewSchema = z
  .object({
    status: z.string().min(1),
    waiting_for: z.array(z.string().min(1)),
    should_wake: z.boolean(),
    has_open_subtasks: z.boolean(),
    control_approvals: z.array(controlApprovalSchema),
    control_message: z.string().nullable(),
    last_error: z.string().nullable(),
  })
  .strict();

export const agentProjectSchema = z
  .object({
    name: z.string().min(1),
    workspace_id: z.string().min(1),
    directory: z.string().min(1),
  })
  .strict();

export const agentRosterEntrySchema = z
  .object({
    session_id: z.string().min(1),
    projects: agentProjectSchema.array(),
    name: z.string().min(1),
    activity: z.enum(["running", "idle"]),
    status: z.enum(["working", "control", "waiting", "idle"]),
  })
  .strict();

export type AgentRosterEntry = z.infer<typeof agentRosterEntrySchema>;

export const attachmentRefSchema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("image"), attachment_id: z.string().regex(/^sha256:[0-9a-f]{64}$/),
    name: z.string().min(1), size: z.number().int().nonnegative(),
    mime: z.enum(["image/png", "image/jpeg", "image/webp", "image/gif"]),
    width: z.number().int().positive(), height: z.number().int().positive() }).strict(),
  z.object({ kind: z.literal("file"), attachment_id: z.string().regex(/^file:[0-9a-f]{32}$/),
    name: z.string().min(1), size: z.number().int().nonnegative() }).strict(),
]);
export type AttachmentRef = z.infer<typeof attachmentRefSchema>;

export const avatarSelectionSchema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("generated"), seed: z.string().min(1) }).strict(),
  z.object({ kind: z.literal("image"), attachment_id: z.string().regex(/^sha256:[0-9a-f]{64}$/) }).strict(),
]);
export const avatarsSchema = z.record(z.string(), avatarSelectionSchema);
export const avatarsChangedEventSchema = z.object({}).strict();
export type AvatarSelection = z.infer<typeof avatarSelectionSchema>;
export type Avatars = z.infer<typeof avatarsSchema>;

export const workspaceSchema = z
  .object({
    workspace_id: z.string().min(1),
    name: z.string().min(1),
    task_root: z.string().min(1),
    full_access: z.boolean(),
    created_at: z.string().min(1),
  })
  .strict();

export type Workspace = z.infer<typeof workspaceSchema>;

export const groupSummarySchema = z
  .object({
    group_id: z.string().min(1),
    favorite: z.boolean(),
    last_activity: z.string().datetime({ offset: true }),
    name: z.string().min(1),
    members: z.array(z.string().min(1)),
  })
  .strict();

export type GroupSummary = z.infer<typeof groupSummarySchema>;

export const groupMessageSchema = z
  .object({
    message_id: z.string().min(1),
    sender: z.string().min(1).nullable(),
    sender_session_id: z.string().min(1).nullable(),
    text: z.string().min(1),
    mentioned_agents: z.array(z.string().min(1)),
    reply_to: z.string().min(1).nullable(),
    occurred_at: z.string().min(1),
  })
  .strict();

export type GroupMessage = z.infer<typeof groupMessageSchema>;

export const groupViewSchema = groupSummarySchema
  .extend({
    dissolved: z.boolean(),
    calling: z.array(z.string().min(1)),
    member_sessions: z.record(z.string(), z.string().min(1)),
    messages: z.array(groupMessageSchema),
  })
  .strict();

export type GroupView = z.infer<typeof groupViewSchema>;

export const directorySelectionSchema = z
  .object({
    directory: z
      .object({ path: z.string().min(1), name: z.string().min(1) })
      .strict()
      .nullable(),
  })
  .strict();

export type DirectorySelection = z.infer<typeof directorySelectionSchema>;


export const routineSchema = z
  .object({
    routine_id: z.string().min(1),
    name: z.string().min(1),
    intent: z.string().min(1),
    schedule: z.string().min(1),
    state: z.enum(["active", "paused", "paused_by_user", "paused_unwatched"]),
    next_run: z.string().datetime({ offset: true }).nullable(),
    last_run: z.string().datetime({ offset: true }).nullable(),
  })
  .strict();

export type Routine = z.infer<typeof routineSchema>;

export const routineFireSchema = z
  .object({
    fire_id: z.string().min(1),
    planned_at: z.string().datetime({ offset: true }),
    fired_at: z.string().datetime({ offset: true }),
    delivered_at: z.string().datetime({ offset: true }).nullable(),
    output_id: z.string().min(1).nullable(),
  })
  .strict();

export type RoutineFire = z.infer<typeof routineFireSchema>;

export const eventSourceSchema = z.enum(["mail", "github"]);
export type EventSource = z.infer<typeof eventSourceSchema>;
export const githubEventKindSchema = z.enum([
  "opened", "pushed", "ready_for_review", "wrong_base", "checks_finished", "conflicting",
  "merged", "closed", "main_ci_failed", "main_ci_still_red", "main_ci_recovered",
]);
export type GithubEventKind = z.infer<typeof githubEventKindSchema>;

const eventSubscriptionBase = z.object({
  subscription_id: z.string().min(1), source_key: z.string().min(1),
  owner: z.string().min(1), owner_session_id: z.string().min(1), created_by: z.enum(["bot", "user"]),
  note: z.string(),
  status: z.enum(["active", "paused_by_user", "paused_for_absence", "expired", "cancelled"]),
  effective_after: z.string().datetime({ offset: true }), created_at: z.string().datetime({ offset: true }),
  updated_at: z.string().datetime({ offset: true }),
  last_error: z.string().nullable().optional(), error_kind: z.string().nullable().optional(),
});
const mailEventFiltersSchema = z.object({ sender: z.string().optional() }).strict();
const githubEventFiltersSchema = z.object({
  repo: z.string().min(1), pr: z.number().int().positive().optional(),
  kinds: githubEventKindSchema.array().optional(), author: z.string().optional(),
}).strict();
export const eventSubscriptionSchema = z.discriminatedUnion("source", [
  eventSubscriptionBase.extend({ source: z.literal("mail"), filters: mailEventFiltersSchema }),
  eventSubscriptionBase.extend({ source: z.literal("github"), filters: githubEventFiltersSchema }),
]);
export type EventSubscription = z.infer<typeof eventSubscriptionSchema>;
export const createEventSubscriptionSchema = z.discriminatedUnion("source", [
  z.object({ source: z.literal("mail"), sender: z.string(), note: z.string() }).strict(),
  githubEventFiltersSchema.extend({ source: z.literal("github"), note: z.string() }),
]);
export type CreateEventSubscription = z.infer<typeof createEventSubscriptionSchema>;

export const eventSubscriptionsSchema = z.object({
  subscriptions: eventSubscriptionSchema.array(),
  recent_deliveries: z.object({
    delivery_id: z.string().min(1), source: eventSourceSchema, source_key: z.string().min(1),
    event_kind: z.string(), summary: z.string(), delivered_at: z.string().datetime({ offset: true }),
  }).array(),
  sources: z.object({
    source: eventSourceSchema, source_key: z.string().optional(),
    label: z.string(), ready: z.boolean(), address: z.string().nullable(),
    status: z.enum(["ready", "not_installed", "unauthorized", "error"]), message: z.string().nullable(),
  }).array(),
});
export type EventSubscriptions = z.infer<typeof eventSubscriptionsSchema>;

export const toolStatusSchema = z.enum([
  "queued",
  "running",
  "succeeded",
  "failed",
  "unknown",
]);

const toolItemSchema = z
  .object({
    command_id: z.string().min(1),
    name: z.string().min(1),
    status: toolStatusSchema,
    error: z.string().min(1).nullable(),
    arguments: z.record(z.string(), z.unknown()),
  })
  .strict();

export const workPlanSchema = z.object({
  objective: z.string().min(1),
  steps: z.array(z.object({
    text: z.string().min(1),
    status: z.enum(["pending", "in_progress", "completed"]),
  }).strict()).min(1),
  note: z.string().min(1).nullable(),
}).strict();

export type WorkPlan = z.infer<typeof workPlanSchema>;

export const conversationViewSchema = z
  .object({
    deleted: z.boolean(),
    agent_name: z.string().min(1).nullable(),
    session_id: z.string().min(1),
    workspace_id: z.string().min(1).nullable(),
    revision: z.number().int().nonnegative(),
    items: z.array(
      z.discriminatedUnion("kind", [
        z.object({
          kind: z.literal("private_message"),
          message_id: z.string().min(1),
          thread_id: z.string().min(1),
          direction: z.enum(["sent", "received"]),
          peer_session_id: z.string().min(1),
          peer: z.string().min(1),
          text: z.string().min(1),
          reply_to: z.string().nullable(),
          occurred_at: z.string().datetime({ offset: true }),
        }).strict(),
        z
          .object({
            kind: z.literal("user"),
            message_id: z.string().min(1),
            delivery_id: z.string().min(1).nullish(),
            text: z.string().min(1),
            occurred_at: z.string().datetime({ offset: true }),
            images: z.array(z.string().regex(/^sha256:[0-9a-f]{64}$/)),
            files: z.array(z.object({
              attachment_id: z.string().regex(/^file:[0-9a-f]{32}$/),
              name: z.string().min(1),
              size: z.number().int().nonnegative(),
            }).strict()),
          })
          .strict(),
        z
          .object({
            kind: z.literal("step"),
            step_id: z.string().min(1),
            output_id: z.string().min(1),
            recipient: z.enum(["user", "main"]).nullish(),
            clarification: z.object({
              question_id: z.string().min(1),
              options: z.array(z.string().min(1)),
              answer: z.string().min(1).nullable(),
              deadline: z.object({
                at: z.string().datetime({ offset: true }),
                plan: z.string().min(1),
                reached: z.boolean(),
              }).strict().nullish(),
            }).strict().nullish(),
            text: z.string().min(1).nullable(),
            thinking: z.string().min(1).nullable(),
            tools: z.array(toolItemSchema),
            occurred_at: z.string().datetime({ offset: true }),
            files: z.array(z.object({
              attachment_id: z.string().regex(/^file:[0-9a-f]{32}$/),
              name: z.string().min(1),
              size: z.number().int().nonnegative(),
            }).strict()).default([]),
          })
          .strict(),
      ]),
    ),
    session: sessionViewSchema,
    external_tasks: externalTaskSchema.array(),
    compact_count: z.number().int().nonnegative(),
    context_input_tokens: z.number().int().nonnegative().nullable(),
    compact_phase: z.enum(["running", "ready", "failed"]).nullable(),
    waiting_until: z.string().datetime({ offset: true }).nullable(),
    work_plan: workPlanSchema.nullable(),
    work_plan_updates: z.array(z.object({
      step_id: z.string().min(1),
      plan: workPlanSchema.nullable(),
    }).strict()),
    subtask_terminals: z.array(z.object({
      command_id: z.string().min(1),
      child_session_id: z.string().min(1),
      failure: z.string().nullable(),
      reason: z.string().nullable(),
    }).strict()).optional(),
  })
  .strict();

export const connectedEventSchema = z
  .object({ connection_id: z.string().min(1) })
  .strict();

export const sessionActivityEventSchema = z
  .object({
    session_id: z.string().min(1),
    activity: z.enum(["running", "idle"]),
  })
  .strict();

export const scheduleChangedEventSchema = z
  .object({ session_id: z.string().min(1) })
  .strict();

export const groupChangedEventSchema = z
  .object({ group_id: z.string().min(1) })
  .strict();

export const sessionFailedEventSchema = z
  .object({
    session_id: z.string().min(1),
    message: z.string().min(1),
  })
  .strict();

export const previewStartedEventSchema = z
  .object({
    session_id: z.string().min(1),
    output_id: z.string().min(1),
  })
  .strict();

export const previewDeltaEventSchema = z
  .object({
    session_id: z.string().min(1),
    output_id: z.string().min(1),
    text: z.string().min(1),
  })
  .strict();

export const previewAbortedEventSchema = z
  .object({
    session_id: z.string().min(1),
    output_id: z.string().min(1),
  })
  .strict();

export const thinkingStartedEventSchema = previewStartedEventSchema;
export const thinkingDeltaEventSchema = previewDeltaEventSchema;
export const thinkingFinishedEventSchema = previewAbortedEventSchema;

export const outputFinalEventSchema = z
  .object({
    session_id: z.string().min(1),
    output_id: z.string().min(1),
    text: z.string().min(1),
  })
  .strict();

export const toolProgressEventSchema = z
  .object({
    session_id: z.string().min(1),
    command_id: z.string().min(1),
    name: z.string().min(1),
    status: z.enum(["running", "settled"]),
  })
  .strict();

export const modelProfileSchema = z.object({
  model: z.string().min(1),
  compact_threshold_tokens: z.number().int().positive(),
  reasoning_effort: z.string().min(1).optional(),
}).strict();

export const modelConfigSchema = z.object({
  model: z.object({
    default: z.string().nullable(),
    candidates: modelProfileSchema.array(),
  }).strict(),
}).strict();


export const modelSettingsSchema = z.object({
  config: modelConfigSchema,
  connections_path: z.string().min(1),
  providers: z.object({
    provider: z.string().min(1),
    configured: z.boolean(),
    missing: z.string().nullable(),
    local: z.boolean(),
  }).strict().array(),
}).strict();

export const modelCatalogSchema = z.object({
  model: z.string().min(1), name: z.string().min(1),
  context_window: z.number().int().positive().nullable(),
  reasoning_levels: z.string().min(1).array(),
  default_reasoning_effort: z.string().nullable(),
  web_search: z.boolean(),
}).strict().array();
export type ModelCatalog = z.infer<typeof modelCatalogSchema>;

export const modelCatalogErrorSchema = z.object({
  detail: z.string(),
  code: z.literal("chatgpt_reauthorization_required").optional(),
}).strict();
export const chatGPTAuthorizationStartSchema = z.object({ authorization_id: z.string().min(1) }).strict();
export const chatGPTAuthorizationStatusSchema = z.discriminatedUnion("state", [
  z.object({ state: z.literal("waiting") }).strict(),
  z.object({ state: z.literal("connected") }).strict(),
  z.object({ state: z.literal("failed"), message: z.string() }).strict(),
]);
export type ChatGPTAuthorizationStatus = z.infer<typeof chatGPTAuthorizationStatusSchema>;

const searchProviderSchema = z.enum(["deepseek", "openai", "openai-chatgpt"]);
export const searchConfigSchema = z.object({
  enabled: z.boolean(), provider: searchProviderSchema, openai_model: z.string().nullable(),
}).strict();
export type SearchConfig = z.infer<typeof searchConfigSchema>;
export const imageConfigSchema = z.object({enabled:z.boolean(), model:z.string().nullable()}).strict();
export type ImageConfig = z.infer<typeof imageConfigSchema>;
export const imageCatalogSchema = z.object({model:z.string(), name:z.string()}).strict().array();
export type ImageCatalog = z.infer<typeof imageCatalogSchema>;
export const searchResultSchema = z.object({
  query: z.string(), provider: searchProviderSchema, model: z.string().nullable(),
  elapsed_ms: z.number().int().nonnegative(), searched: z.boolean(), summary: z.string().nullable(),
  sources: z.object({title: z.string(), url: z.string(), snippet: z.string()}).strict().array(),
}).strict();
export type SearchResult = z.infer<typeof searchResultSchema>;

export const sessionModelSchema = z.object({
  selected: modelProfileSchema.nullable(),
  effective: modelProfileSchema.nullable(),
  pending: z.boolean(),
}).strict();

export const modelTestResultSchema = z.object({
  model: z.string().min(1),
  ok: z.boolean(),
  message: z.string().min(1),
  elapsed_ms: z.number().int().nonnegative(),
}).strict();

export const contextUsageEventSchema = z
  .object({
    session_id: z.string().min(1),
    used: z.number().int().nonnegative(),
    compact_threshold_tokens: z.number().int().positive(),
  })
  .strict();

export const conversationStatusEventSchema = z
  .object({
    session_id: z.string().min(1),
    compact_count: z.number().int().nonnegative(),
    compact_phase: z.enum(["running", "ready", "failed"]).nullable(),
  })
  .strict();

export const subtaskSummarySchema = z.object({
  command_id: z.string().min(1),
  child_session_id: z.string().min(1),
  task: z.string().min(1),
  status: z.enum(["creating", "running", "waiting", "closed", "failed"]),
}).strict();
export type SubtaskSummary = z.infer<typeof subtaskSummarySchema>;

export const subtaskObservationSchema = z.object({
  session_id: z.string().min(1),
  task: z.string().min(1),
  activity: z.enum(["running", "idle"]),
  conversation: conversationViewSchema.nullable(),
  closing: z.boolean(),
  result: z.object({
    failure: z.string().nullable(), reason: z.string().nullable(),
  }).strict().nullable(),
}).strict();

export type SubtaskObservation = z.infer<typeof subtaskObservationSchema>;
export type ConversationView = z.infer<typeof conversationViewSchema>;
export type ConversationItem = ConversationView["items"][number];
export type ToolStatus = z.infer<typeof toolStatusSchema>;
export type ModelProfile = z.infer<typeof modelProfileSchema>;
export type ModelConfig = z.infer<typeof modelConfigSchema>;
export type ModelSettings = z.infer<typeof modelSettingsSchema>;
export type ModelTestResult = z.infer<typeof modelTestResultSchema>;
export type SessionModel = z.infer<typeof sessionModelSchema>;

export const backgroundCommandSchema = z.object({
  command_id: z.string(), pid: z.number().int().nullable(), command: z.string(), cwd: z.string(),
  started_at: z.string(), state: z.enum(["running", "completed", "stopped", "unknown"]),
  exit_code: z.number().int().nullable(), duration_ms: z.number().int(),
});
export type BackgroundCommand = z.infer<typeof backgroundCommandSchema>;
