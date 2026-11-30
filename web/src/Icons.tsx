// 20px line icons for the app rail and panel chrome (drawn here: no icon font / CDN, works air-gapped).
const P: Record<string, string> = {
  home: "M3 10.5 10 4l7 6.5V17a1 1 0 0 1-1 1h-4v-5H8v5H4a1 1 0 0 1-1-1z",
  import: "M10 3v9m0 0-3.5-3.5M10 12l3.5-3.5M4 13v3a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-3",
  live: "M2 10h3l2-5 3 10 2-6 1.5 3H18",
  programs: "M3 6a1 1 0 0 1 1-1h4l2 2h6a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z",
  assets: "M10 2.5 16.5 6v8L10 17.5 3.5 14V6zM10 10l6.5-4M10 10v7.5M10 10 3.5 6",
  people: "M7 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm-5 8a5 5 0 0 1 10 0M13.5 9a2.5 2.5 0 1 0 0-5M15 12.2A4.5 4.5 0 0 1 18 17",
  audit: "M5 3h10a1 1 0 0 1 1 1v13l-2.5-1.5L11 17l-2.5-1.5L6 17l-2-1.5V4a1 1 0 0 1 1-1zm2 4h6M7 10h6",
  system: "M10 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM10 2v2m0 12v2M2 10h2m12 0h2M4.3 4.3l1.4 1.4m8.6 8.6 1.4 1.4m0-11.4-1.4 1.4m-8.6 8.6-1.4 1.4",
  search: "M9 15a6 6 0 1 0 0-12 6 6 0 0 0 0 12zm4.5-1.5L17 17",
  more: "M5 10h.01M10 10h.01M15 10h.01",
  grip: "M7.5 5h.01M12.5 5h.01M7.5 10h.01M12.5 10h.01M7.5 15h.01M12.5 15h.01",
  expand: "M4 8V4h4M16 8V4h-4M4 12v4h4M16 12v4h-4",
  play: "M7 4.5v11l9-5.5z",
  pause: "M7 4.5v11M13 4.5v11",
  back: "M15 5 9 10l6 5M9 5 3 10l6 5",
  fwd: "M5 5l6 5-6 5M11 5l6 5-6 5",
  signal: "M2 12h3l2-6 3 9 2-5 2 2h4",
  flag: "M5 17V3m0 1h9l-2 3.5 2 3.5H5",
  maritime: "M10 3v12m-3-9h6M5 12a5 5 0 0 0 10 0M10 3a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3z",
  plug: "M7 3v4m6-4v4M5 7h10v3a5 5 0 0 1-10 0zm5 8v2",
  share: "M14.5 6.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM5.5 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm9 5.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM7.3 9l5.4-2.6M7.3 11l5.4 2.6",
  autonomy: "M3 6.5 10 3l7 3.5L10 10zM3 10l7 3.5 7-3.5M3 13.5 10 17l7-3.5",
};

export function Icon({ name, size = 18, title }: { name: keyof typeof P | string; size?: number; title?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={name === "more" || name === "grip" ? 2.6 : 1.5}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden={title ? undefined : true} role={title ? "img" : undefined}>
      {title && <title>{title}</title>}
      <path d={P[name] ?? ""} />
    </svg>
  );
}
