import { Button } from "@/components/ui/button";
import type { ClarificationOption } from "@/types/contracts";

export const opaqueChoice = (value: string) =>
  /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value);

export function ClarificationChoices({
  options,
  onChoose,
  onMetric,
}: {
  options: ClarificationOption[];
  onMetric: (selection: { selectedMetricId: string; clarificationSelected: true }) => void;
  onChoose: (option: ClarificationOption) => void;
}) {
  if (!options.length) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {options.map((option, i) => (
        <Button
          key={option.anchored_table ?? option.value}
          variant="outline"
          size="sm"
          className="border-cb-primary-border bg-white text-cb-primary hover:bg-blue-50"
          onClick={() => {
            const metricId = option.metric_id ?? (!option.binding && !option.anchored_table &&
              opaqueChoice(option.value) ? option.value : null);
            if (metricId) return onMetric({ selectedMetricId: metricId, clarificationSelected: true });
            onChoose(option);
          }}
        >
          {option.anchored_table && /[a-z_]/i.test(option.label)
            ? `业务数据集 ${i + 1}`
            : option.label}
        </Button>
      ))}
    </div>
  );
}
