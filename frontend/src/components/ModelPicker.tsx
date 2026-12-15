import { useState } from "react";

export interface PickerOption {
  id: string;
  label: string;
}

interface Props {
  value: string;
  /** Empty: nothing to pick from, so the name is typed */
  options: PickerOption[];
  /** What choosing no model means */
  emptyLabel: string;
  placeholder: string;
  disabled: boolean;
  className: string;
  onChange(value: string): void;
}

const MANUAL = "\0manual";

/** Choose a model from a list, or type a name that is not listed. */
export function ModelPicker(props: Props) {
  const { value, options, emptyLabel, placeholder, disabled, className, onChange } = props;
  const [typing, setTyping] = useState(false);

  if (typing || options.length === 0) {
    return (
      <>
        <input
          type="text"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          disabled={disabled}
          autoFocus={typing}
          autoComplete="off"
          spellCheck={false}
          className={className}
        />
        {options.length > 0 && (
          <button
            type="button"
            onClick={() => setTyping(false)}
            className="text-xs text-slate-500 underline"
          >
            一覧から選ぶ
          </button>
        )}
      </>
    );
  }
  const listed = !value || options.some((o) => o.id === value);
  return (
    <select
      value={value}
      onChange={(e) => (e.target.value === MANUAL ? setTyping(true) : onChange(e.target.value))}
      disabled={disabled}
      className={className}
    >
      <option value="">{emptyLabel}</option>
      {!listed && <option value={value}>{value}（一覧にありません）</option>}
      {options.map((o) => (
        <option key={o.id} value={o.id}>
          {o.label === o.id ? o.id : `${o.label}（${o.id}）`}
        </option>
      ))}
      <option value={MANUAL}>モデル名を入力する…</option>
    </select>
  );
}
