"use client";

import { useEffect, useId, useRef, type CSSProperties } from "react";
import styles from "./StarRating.module.css";

interface StarRatingProps {
  id?: string;
  value: number | null;
  onChange: (value: number | null) => void;
  disabled?: boolean;
  ariaLabel?: string;
  unratedLabel: string;
  ratedLabel: (rating: number) => string;
  clearLabel: string;
}

export function StarRating({
  id,
  value,
  onChange,
  disabled = false,
  ariaLabel,
  unratedLabel,
  ratedLabel,
  clearLabel,
}: StarRatingProps) {
  const autoId = useId();
  const inputId = id || autoId;
  const inputRef = useRef<HTMLInputElement>(null);
  const numeric = value ?? 0;
  const displayText = numeric > 0 ? ratedLabel(numeric) : unratedLabel;

  useEffect(() => {
    const clearPreview = () => inputRef.current?.style.removeProperty("--pointer-x");
    window.addEventListener("blur", clearPreview);
    return () => window.removeEventListener("blur", clearPreview);
  }, []);

  const clearPreview = () => inputRef.current?.style.removeProperty("--pointer-x");

  const handlePointerMove = (event: React.PointerEvent<HTMLInputElement>) => {
    const el = inputRef.current;
    if (!el || event.pointerType === "touch" || disabled) return;
    const { left, right, width } = el.getBoundingClientRect();
    if (!width) return;
    const isRtl = getComputedStyle(el).direction === "rtl";
    const x = isRtl ? right - event.clientX : event.clientX - left;
    el.style.setProperty("--pointer-x", String(Math.min(1, Math.max(0, x / width))));
  };

  const inlineStyle = {
    "--min": 0,
    "--max": 5,
    "--step": 1,
    "--control-value": numeric,
  } as CSSProperties;

  return (
    <div className={styles.wrapper}>
      <input
        ref={inputRef}
        id={inputId}
        type="range"
        min={0}
        max={5}
        step={1}
        value={numeric}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-valuetext={displayText}
        className={styles.rating}
        style={inlineStyle}
        onChange={(event) => {
          clearPreview();
          const next = Number(event.target.value);
          onChange(next >= 1 && next <= 5 ? next : null);
        }}
        onPointerMove={handlePointerMove}
        onPointerLeave={clearPreview}
        onPointerCancel={clearPreview}
        onBlur={clearPreview}
      />
      <output htmlFor={inputId} aria-hidden="true" className={styles.readout}>
        {displayText}
      </output>
      {numeric > 0 ? (
        <button
          type="button"
          disabled={disabled}
          className={`focus-ring ${styles.clearButton}`}
          onClick={() => {
            clearPreview();
            onChange(null);
          }}
        >
          {clearLabel}
        </button>
      ) : null}
    </div>
  );
}
