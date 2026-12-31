import Link from "next/link";
import { Show } from "@clerk/nextjs";
import { HeroScene } from "@/components/hero-scene";
import { LandingInstall } from "@/components/landing-install";

const STEPS = [
  {
    title: "Pair your Pi",
    text: "Connect your Raspberry Pi to your account with a short code.",
  },
  {
    title: "Choose your files",
    text: (
      <>
        Pick your <span className="font-mono">.onnx</span> model and a{" "}
        <span className="font-mono">.zip</span> of example images, both on your own computer.
      </>
    ),
  },
  {
    title: "Set your limits",
    text: "Choose the speed, memory and accuracy you need.",
  },
  {
    title: "Download",
    text: "EdgeMason tests compressed versions on your Pi and gives you the one that fits.",
  },
];

export default function WelcomePage() {
  return (
    <main>
      <HeroScene>
        <div className="hero-panel">
          <h1 className="hero-title">Fit your model to your Raspberry Pi</h1>
          <p className="hero-sub">
            EdgeMason shrinks your ONNX image-classification model until it meets the speed, memory
            and accuracy limits you set — measured by running it on your own Pi, not estimated.
          </p>
          <div className="hero-ctas">
            <Show when="signed-out">
              <Link href="/sign-up" className="btn">
                Sign up
              </Link>
              <Link href="/sign-in" className="btn-outline">
                Sign in
              </Link>
            </Show>
            <Show when="signed-in">
              <Link href="/" className="btn">
                Go to your devices
              </Link>
              <Link href="/jobs" className="btn-outline">
                Your measurements
              </Link>
            </Show>
          </div>
        </div>
      </HeroScene>

      <section id="how" className="landing-block">
        <h2 style={{ fontSize: 26, maxWidth: "16ch", marginBottom: 44 }}>How it works</h2>
        <div className="step-rail">
          {STEPS.map((step, n) => (
            <div key={step.title} className="step">
              <div className="step-num">{n + 1}</div>
              <h3 style={{ fontSize: 19 }}>{step.title}</h3>
              <p
                style={{
                  marginTop: 8,
                  fontSize: 16,
                  color: "var(--color-muted-2)",
                  maxWidth: "56ch",
                }}
              >
                {step.text}
              </p>
            </div>
          ))}
        </div>
      </section>

      <LandingInstall />
    </main>
  );
}
