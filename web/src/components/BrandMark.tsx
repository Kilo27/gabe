import { useId } from "react";

/** Gabe's mark: the app icon (packaging/icon.svg) cropped to its tile. */
export function BrandMark({ size = 28 }: { size?: number }) {
  const id = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const tile = `bm-tile-${id}`;
  const ink = `bm-ink-${id}`;
  return (
    <svg className="brand-mark" width={size} height={size} viewBox="100 100 824 824" aria-hidden focusable="false">
      <defs>
        <linearGradient id={tile} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset="1" stopColor="#eef0f5" />
        </linearGradient>
        <linearGradient id={ink} gradientUnits="userSpaceOnUse" x1="300" y1="230" x2="800" y2="810">
          <stop offset="0" stopColor="#7a5cff" />
          <stop offset="1" stopColor="#2f97ff" />
        </linearGradient>
      </defs>
      <rect x="100" y="100" width="824" height="824" rx="186" fill={`url(#${tile})`} />
      <g transform="translate(-34 8)">
        <g fill="none" stroke={`url(#${ink})`} strokeWidth="100">
          <circle cx="480" cy="420" r="130" />
          <path d="M610 240V630A130 130 0 0 1 367.42 695" />
        </g>
        <path
          fill={`url(#${ink})`}
          d="M736 228C742.84 276.64 763.36 297.16 812 304 763.36 310.84 742.84 331.36 736 380 729.16 331.36 708.64 310.84 660 304 708.64 297.16 729.16 276.64 736 228Z"
        />
      </g>
    </svg>
  );
}
