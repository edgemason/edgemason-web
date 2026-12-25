"use client";

import { useEffect, useState, type ReactNode } from "react";

const STEPS: { title: string; text: ReactNode; tone: string; icon: ReactNode }[] = [
  {
    title: "Pair your Pi",
    text: "Connect your Raspberry Pi to your account with a short code.",
    tone: "bg-[#d3e3fd] stroke-[#0b57d0]",
    icon: (
      <>
        <rect x="6" y="6" width="12" height="12" rx="1" />
        <path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" />
      </>
    ),
  },
  {
    title: "Choose your files",
    text: (
      <>
        Pick your <code>.onnx</code> model and a <code>.zip</code> of example images on your own computer.
      </>
    ),
    tone: "bg-[#f9dedc] stroke-[#b3261e]",
    icon: <path d="M12 16V4M7 9l5-5 5 5M4 16v4h16v-4" />,
  },
  {
    title: "Set your limits",
    text: "Choose the speed, memory and accuracy you need.",
    tone: "bg-[#ffefc9] stroke-[#9a6700]",
    icon: (
      <>
        <path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h10M18 18h2" />
        <circle cx="16" cy="6" r="2" />
        <circle cx="10" cy="12" r="2" />
        <circle cx="16" cy="18" r="2" />
      </>
    ),
  },
  {
    title: "Download",
    text: "EdgeMason tests compressed versions on your Pi and gives you the one that fits.",
    tone: "bg-[#c4eed0] stroke-[#146c2e]",
    icon: <path d="M12 4v12M7 11l5 5 5-5M4 20h16" />,
  },
];

const CONTROL =
  "h-10 min-w-10 cursor-pointer rounded-full bg-paper shadow-[0_1px_2px_rgb(60_64_67/0.3)]";

export function StepCarousel() {
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [hovered, setHovered] = useState(false);

  const show = (next: number) => setIndex((next + STEPS.length) % STEPS.length);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setPlaying(false);
    }
  }, []);

  // Depending on index restarts the 5s wait after a manual step change.
  useEffect(() => {
    if (!playing || hovered) return;
    const timer = setTimeout(() => setIndex((i) => (i + 1) % STEPS.length), 5000);
    return () => clearTimeout(timer);
  }, [playing, hovered, index]);

  return (
    <section
      className="rounded-[28px] bg-tint"
      aria-roledescription="carousel"
      aria-label="How it works"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onKeyDown={(e) => {
        if (e.key === "ArrowLeft") show(index - 1);
        if (e.key === "ArrowRight") show(index + 1);
      }}
    >
      <div className="overflow-hidden">
        <div
          className="flex transition-transform duration-500"
          style={{ transform: `translateX(-${index * 100}%)` }}
        >
          {STEPS.map((step, n) => (
            <div
              key={step.title}
              className="flex basis-full shrink-0 flex-wrap items-center justify-center gap-10 p-10"
              role="group"
              aria-roledescription="slide"
              aria-label={`Step ${n + 1} of ${STEPS.length}`}
              aria-hidden={n !== index}
            >
              <div
                className={`flex h-36 w-36 items-center justify-center rounded-full ${step.tone}`}
                aria-hidden="true"
              >
                <svg
                  viewBox="0 0 24 24"
                  className="h-16 w-16 fill-none stroke-[1.6]"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  {step.icon}
                </svg>
              </div>
              <div className="min-w-0 flex-[0_1_420px]">
                <p className="text-[14px] font-medium text-accent">
                  Step {n + 1} of {STEPS.length}
                </p>
                <h3 className="my-1 text-[28px] leading-tight">{step.title}</h3>
                <p className="text-[17px] text-measure">{step.text}</p>
              </div>
            </div>
          ))}
        </div>
      </div>
      <div className="flex items-center justify-center gap-4 px-4 pb-5">
        <button type="button" className={CONTROL} aria-label="Previous step" onClick={() => show(index - 1)}>
          &#8249;
        </button>
        <div className="flex items-center gap-2">
          {STEPS.map((step, n) => (
            <button
              key={step.title}
              type="button"
              aria-label={`Show step ${n + 1}`}
              aria-current={n === index}
              onClick={() => show(n)}
              className={`h-2.5 cursor-pointer rounded-full transition-all ${
                n === index ? "w-7 bg-accent" : "w-2.5 bg-[#a8c7fa]"
              }`}
            />
          ))}
        </div>
        <button type="button" className={CONTROL} aria-label="Next step" onClick={() => show(index + 1)}>
          &#8250;
        </button>
        <button type="button" className={`${CONTROL} px-4 text-[14px] font-medium`} onClick={() => setPlaying(!playing)}>
          {playing ? "Pause" : "Play"}
        </button>
      </div>
    </section>
  );
}
