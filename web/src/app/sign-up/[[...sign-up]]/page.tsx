import { SignUp } from "@clerk/nextjs";

export default function SignUpPage() {
  return (
    <div className="shell flex justify-center">
      <SignUp />
    </div>
  );
}
