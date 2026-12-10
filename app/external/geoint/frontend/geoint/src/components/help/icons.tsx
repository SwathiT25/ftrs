import * as React from "react";

type IconProps = { size?: number; className?: string };
const base = (size: number) => ({
  width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
  strokeWidth: 2, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true,
});

export const IconSearch = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
);
export const IconDownload = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="M12 3v12" /><path d="m7 11 5 5 5-5" /><path d="M5 21h14" /></svg>
);
export const IconDoc = ({ size = 22, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="M6 3h8l5 5v13H6z" /><path d="M14 3v5h5" /><path d="M9 13h6M9 17h6M9 9h2" /></svg>
);
export const IconClose = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="M6 6l12 12M18 6 6 18" /></svg>
);
export const IconChevronLeft = ({ size = 20, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="m15 5-7 7 7 7" /></svg>
);
export const IconChevronRight = ({ size = 20, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="m9 5 7 7-7 7" /></svg>
);
export const IconZoomIn = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5M11 8v6M8 11h6" /></svg>
);
export const IconZoomOut = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5M8 11h6" /></svg>
);
export const IconExpand = ({ size = 16, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" /></svg>
);
export const IconMenu = ({ size = 20, className }: IconProps) => (
  <svg {...base(size)} className={className}><path d="M4 7h16M4 12h16M4 17h16" /></svg>
);
export const IconFit = ({ size = 18, className }: IconProps) => (
  <svg {...base(size)} className={className}><rect x="4" y="5" width="16" height="14" rx="2" /><path d="M9 12h6" /></svg>
);
