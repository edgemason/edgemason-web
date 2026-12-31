import { SignIn } from "@clerk/nextjs";

export default function SignInPage() {
  return (
    <div className="shell flex justify-center">
      <SignIn />
    </div>
  );
}
