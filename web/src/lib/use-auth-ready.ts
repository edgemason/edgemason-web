"use client";

import { useAuth } from "@clerk/nextjs";

// True once Clerk has finished loading in the browser and confirmed the user is signed in.
//
// Every page that uses this is already gated by Next's middleware, so a signed-out user
// never reaches it — but Clerk's client-side SDK can still be mid-hydration for a moment
// right after the page mounts. Firing an API call before it's ready races the background
// session-token refresh (Clerk mints a new token every ~50s) and can get a false 401 even
// though the user really is signed in. Gate the first fetch on this instead of firing on
// mount unconditionally.
export function useAuthReady(): boolean {
  const { isLoaded, isSignedIn } = useAuth();
  return isLoaded && Boolean(isSignedIn);
}
