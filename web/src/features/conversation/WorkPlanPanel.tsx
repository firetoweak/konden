import { Collapse, Group, Paper, Text, Tooltip, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight, IconCircle, IconCircleCheck, IconCircleDot, IconListCheck } from "@tabler/icons-react";
import { useState } from "react";

import type { WorkPlan } from "../../api/contracts";
const isPlanCompleted = (plan: WorkPlan) => plan.steps.every((step) => step.status === "completed");

const STATUS_LABEL = {
  pending: "待做",
  in_progress: "进行中",
  completed: "已完成",
};

const STATUS_ICON = {
  pending: IconCircle,
  in_progress: IconCircleDot,
  completed: IconCircleCheck,
};

export function WorkPlanPanel({ plan, stopped = false }: { plan: WorkPlan | null; stopped?: boolean }) {
  const [opened, setOpened] = useState(false);
  if (plan === null) {
    return null;
  }
  const completed = plan.steps.filter((step) => step.status === "completed").length;
  const title = isPlanCompleted(plan) ? "已完成计划" : "当前计划";
  const countLabel = `已完成 ${completed}/${plan.steps.length} 项`;
  const progressLabel = `模型记录的计划进度${stopped ? " · 执行已停止" : ""}`;
  const PlanIcon = isPlanCompleted(plan) ? IconCircleCheck : IconListCheck;

  return (
    <Paper className="work-plan" radius="md" withBorder>
      <UnstyledButton
        className="work-plan-toggle"
        aria-label={title}
        aria-description={`${plan.objective}。${progressLabel}。${countLabel}`}
        aria-expanded={opened}
        onClick={() => setOpened((value) => !value)}
      >
        <Group justify="space-between" wrap="nowrap" gap="xs">
          <Group className="work-plan-heading" gap={8} wrap="nowrap">
            <Tooltip label={title}><span className="work-plan-symbol"><PlanIcon aria-hidden="true" size={17} /></span></Tooltip>
            <Text size="sm" fw={600} truncate title={plan.objective}>{plan.objective}</Text>
          </Group>
          <Group gap={8} wrap="nowrap" style={{ flexShrink: 0 }}>
            <span className="work-plan-count" aria-label={countLabel} title={countLabel}>{completed}/{plan.steps.length}</span>
            {opened ? <IconChevronDown size={15} /> : <IconChevronRight size={15} />}
          </Group>
        </Group>
      </UnstyledButton>
      <Collapse expanded={opened}>
        {opened ? (
          <>
          {plan.note === null ? null : <Text size="xs" c="dimmed" px="sm" pb="xs">{plan.note}</Text>}
          {stopped ? <Text size="xs" c="dimmed" px="sm" pb="xs">执行已停止</Text> : null}
          <ol className="work-plan-steps" aria-label="计划事项">
            {plan.steps.map((step, index) => {
              const StepIcon = STATUS_ICON[step.status];
              return <li key={index} data-status={step.status}>
                <span className="work-plan-marker" data-status={step.status} role="img" aria-label={STATUS_LABEL[step.status]}><StepIcon aria-hidden="true" size={16} /></span>
                <Text size="sm" className="pre-wrap">{step.text}</Text>
              </li>;
            })}
          </ol>
          </>
        ) : null}
      </Collapse>
    </Paper>
  );
}
