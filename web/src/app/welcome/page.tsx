import Link from "next/link";
import { Show } from "@clerk/nextjs";
import { StepCarousel } from "@/components/step-carousel";

export default function WelcomePage() {
  return (
    <>
      <section className="pt-10 pb-12 text-center">
        <h1 className="mx-auto max-w-[760px] text-[clamp(2.1rem,6vw,3.5rem)] leading-[1.12]">
          Fit your model to your Raspberry Pi
        </h1>
        <p className="mx-auto mt-5 max-w-[620px] text-[18px] text-measure">
          EdgeMason takes your ONNX image classification model and looks for a smaller, faster
          version that still meets your limits. Speed and memory are measured on your own Pi, not
          estimated.
        </p>
        <div className="mt-8 flex flex-wrap justify-center gap-3">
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
          </Show>
        </div>
      </section>

      <h2 className="mb-5 text-center text-[30px]">How it works</h2>
      <StepCarousel />
    </>
  );
}
