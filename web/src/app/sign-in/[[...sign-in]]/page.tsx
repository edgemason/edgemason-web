import { SignIn } from "@clerk/nextjs";

export default function SignInPage() {
  return (
    <div className="mx-auto flex max-w-[420px] flex-col items-center py-8">
      <h1 className="mb-6 w-full text-left text-[32px] font-bold leading-[1.1] text-ink">
        Sign in
      </h1>
      <SignIn />
    </div>
  );
}
