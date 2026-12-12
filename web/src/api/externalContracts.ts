import { z } from "zod";

export const externalAgentSchema = z.object({
  id: z.string().min(1).max(80).regex(/^[a-z0-9][a-z0-9_-]*$/),
  name: z.string().trim().min(1).max(80),
  command: z.array(z.string().min(1)).min(1).max(40),
  mode: z.string().min(1).max(100),
  enabled: z.boolean(),
}).strict();
export const externalSettingsSchema = z.object({ agents: externalAgentSchema.array() }).strict();
export type ExternalAgent = z.infer<typeof externalAgentSchema>;
export type ExternalSettings = z.infer<typeof externalSettingsSchema>;
export const externalCheckSchema = z.object({ ok: z.boolean(), message: z.string() }).strict();
export const externalActionSchema = z.object({
  ok: z.boolean().nullable(), code: z.string(), error: z.string().optional(), data: z.record(z.string(), z.unknown()),
}).strict();

const externalOperationSchema = z.object({
  title: z.string().nullish(), kind: z.string().nullish(), rawInput: z.unknown().optional(),
  locations: z.array(z.object({ path: z.string(), line: z.number().optional() }).passthrough()).optional(),
  content: z.array(z.unknown()).optional(),
}).strict();
const externalTask = z.object({
  task: z.string().min(1), agent: z.string(), directory: z.string(), brief: z.string(),
  round: z.number().int().nonnegative(), status: z.enum(["starting", "running", "stopping", "ended", "unknown", "unavailable"]),
  reply: z.string(), stop_reason: z.string().nullable(), files: z.string().array(),
  message: z.string().nullable(), can_continue: z.boolean(),
  instructions: z.array(z.object({ text: z.string(), actor: z.enum(["bot", "user"]), round: z.number().int().positive() }).strict()),
  requests: z.array(z.object({
    request: z.string(), operation: externalOperationSchema,
    options: z.array(z.object({ optionId: z.string(), name: z.string(),
      kind: z.enum(["allow_once", "allow_always", "reject_once", "reject_always"]) }).strict()),
    status: z.enum(["bot", "user"]), reason: z.string().nullable(),
  }).strict()),
}).strict();

export const externalTaskSchema = z.union([
  externalTask.extend({ session_id: z.undefined().optional() }),
  externalTask.extend({ session_id: z.string().min(1), session_revision: z.number().int().positive() }),
]);
export type ExternalTask = z.infer<typeof externalTaskSchema>;
export const externalProgressEventSchema = z.object({
  session_id: z.string(), task: z.string(), round: z.number().int().positive(),
  progress: z.object({ text: z.string(),
    tool: z.object({ id: z.string(), title: z.string(), kind: z.string(), status: z.string() }).strict().nullable(),
    plan: z.array(z.object({ content: z.string(), status: z.string() }).strict()),
  }).strict().nullable(),
}).strict();
export type ExternalProgress = z.infer<typeof externalProgressEventSchema>;
