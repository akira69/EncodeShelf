import { useEffect, useState } from "react";
import { Check, Monitor, Moon, Sun } from "lucide-react";

const choices = [
  { value: "system", label: "System", Icon: Monitor },
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
] as const;
type Appearance = (typeof choices)[number]["value"];

function apply(value: string | null): Appearance {
  const mode = value === "light" || value === "dark" ? value : "system";
  document.documentElement.dataset.appearance = mode;
  return mode;
}

export function AppearancePicker() {
  const [mode, setMode] = useState(() => apply(document.documentElement.dataset.appearance ?? null));
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key === "encodeshelf.appearance" || event.key === null) setMode(apply(event.newValue));
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  function select(value: Appearance) {
    setMode(apply(value));
    try {
      localStorage.setItem("encodeshelf.appearance", value);
    } catch {
      // The selection still applies to this session when browser storage is unavailable.
    }
  }
  return (
    <fieldset className="appearance">
      <legend>Appearance</legend>
      <div>
        {choices.map(({ value, label, Icon }) => (
          <label key={value} title={value === "system" ? "Use system appearance" : label + " mode"}>
            <input type="radio" name="appearance" value={value} checked={value === mode}
              onChange={() => select(value)} />
            <Icon size={16} aria-hidden="true" />
            <span>{label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

const accents = ["Purple", "Indigo", "Blue", "Sky", "Teal", "Emerald", "Olive", "Gold", "Orange", "Rose", "Magenta", "Slate"] as const;
type Accent = (typeof accents)[number];

function applyAccent(value?: string | null): Accent {
  const accent = accents.find(name => name === value) ?? "Purple";
  document.documentElement.dataset.accent = accent;
  return accent;
}

export function useAccent() {
  const [accent, setAccent] = useState(() => applyAccent(document.documentElement.dataset.accent));
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key === "encodeshelf.accent" || event.key === null) setAccent(applyAccent(event.newValue));
    }
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  function chooseAccent(value: Accent) {
    setAccent(applyAccent(value));
    try {
      localStorage.setItem("encodeshelf.accent", value);
    } catch {
      // Browsers with storage disabled still apply the accent for this session.
    }
  }
  return { accent, chooseAccent };
}

export function AccentPicker({ accent, chooseAccent }: ReturnType<typeof useAccent>) {
  return (
    <fieldset className="accent-picker">
      <legend>Accent color</legend>
      <span className="accent-name">{accent}</span>
      <div className="accent-swatches">
        {accents.map(name => (
          <label key={name} data-accent={name} title={name}>
            <input type="radio" name="accent-color" aria-label={name} checked={name === accent}
              onChange={() => chooseAccent(name)} />
            <span aria-hidden="true">{name === accent && <Check size={14} strokeWidth={3} />}</span>
            <small aria-hidden="true">{name}</small>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
