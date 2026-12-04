import { Switch } from "../ui";
import { useModels } from "../api/queries";
import { SPEED_DRIVERS } from "../api/types";
import type { ModelOption, Speed } from "../api/types";

const SPEEDS: { speed: Speed; label: string; description: string }[] = [
  {
    speed: "fast",
    label: "Fast",
    description: "Faster responses that use more of the plan's usage. The provider can still answer at standard speed",
  },
  {
    speed: "ultrafast",
    label: "Ultrafast",
    description: "The fastest responses, for latency-sensitive work. Uses more of the plan's usage",
  },
];

// The speed to keep after switching to `model`: unchanged while the model list
// is loading, cleared when the new model doesn't offer it.
export function speedFor(models: ModelOption[] | undefined, model: string, speed: Speed | null): Speed | null {
  if (!speed || !models) return speed;
  const offered = models.find((m) => m.id === model)?.speeds ?? [];
  return offered.includes(speed) ? speed : null;
}

export function SpeedField({
  driver, model, value, onChange,
}: {
  driver: string;
  model: string;
  value: Speed | null;
  onChange: (v: Speed | null) => void;
}) {
  const models = useModels(driver).data?.models;
  if (!SPEED_DRIVERS.includes(driver)) return null;
  const offered = models?.find((m) => m.id === model)?.speeds ?? [];
  return (
    <>
      {SPEEDS.filter((s) => offered.includes(s.speed)).map(({ speed, label, description }) => (
        <div key={speed} style={{ marginTop: 14, display: "flex", alignItems: "center", gap: 10 }}>
          <Switch
            on={value === speed}
            aria-label={label}
            onClick={() => onChange(value === speed ? null : speed)}
          />
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 13, color: "var(--ink-2)" }}>{label}</div>
            <div style={{ fontSize: 11.5, color: "var(--muted)" }}>{description}</div>
          </div>
        </div>
      ))}
    </>
  );
}
