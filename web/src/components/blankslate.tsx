import type { ReactNode } from "react";

const ICONS = {
  chip: (
    <>
      <rect x="6" y="6" width="12" height="12" rx="1" />
      <path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" />
    </>
  ),
  chart: <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />,
};

export function Blankslate({
  icon,
  title,
  children,
}: {
  icon: keyof typeof ICONS;
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="blankslate">
      <svg
        viewBox="0 0 24 24"
        className="mx-auto h-14 w-14 rounded-full bg-[#d3e3fd] fill-none stroke-[#0b57d0] stroke-[1.6] p-3.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        {ICONS[icon]}
      </svg>
      <h2 className="mt-4 mb-1 text-[23px]">{title}</h2>
      <p className="text-[15px] text-measure">{children}</p>
    </div>
  );
}
