// Firebase client SDK for flight-deals-app Couple Room.
// Project: savetheday-2377a (reused — couple rooms share the same Firestore.
//   Collections are namespaced: coupleRooms, coupleSpots, coupleAds.)
// Hermes 2026-08-11.
//
// F-06/F-11 fix (2026-08-13): env vars are always present in Vercel production
// (verified 2026-08-13), so we can initialize at module-eval time. The previous
// lazy-Proxy approach (commit e149bac) broke at runtime: Firebase SDK v12.17.1
// checks `db instanceof Firestore` inside `doc()` / `setDoc()` / `collection()`,
// and a Proxy wrapping `{}` fails the instanceof check, throwing
// "Expected first argument to doc() to be a CollectionReference, a DocumentReference
// or FirebaseFirestore" — even though `collection(db, ...)` looked fine because
// those paths go through the Proxy's `get` trap.
//
// If you ever need to support builds without NEXT_PUBLIC_FIREBASE_* env vars,
// wrap the `initializeApp()` call in a try/catch + dynamic import pattern,
// NOT a Proxy.
//
// Server-side code should import from `@/lib/firebase/admin` instead.

import { initializeApp, getApps, type FirebaseApp } from 'firebase/app';
import { getFirestore, type Firestore } from 'firebase/firestore';
import { getAuth, signInAnonymously, type Auth } from 'firebase/auth';

const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID,
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
};

const _app: FirebaseApp =
  getApps().length === 0 ? initializeApp(firebaseConfig) : getApps()[0];

export const db: Firestore = getFirestore(_app);
export const auth: Auth = getAuth(_app);
// Firebase's emails and reset page have no zh-HK text and fall back to English.
auth.languageCode = 'zh-TW';

/**
 * Returns the UID of whoever is signed in, and signs in anonymously only when
 * nobody is. signInAnonymously() replaces a Google or email user, so it must
 * not run for them. Only the sign-in in progress is shared: a remembered UID
 * would be wrong after the user signs in on /match/account.
 */
let _anonSignIn: Promise<string> | null = null;
export async function ensureAnonAuth(): Promise<string> {
  await auth.authStateReady();
  if (auth.currentUser) return auth.currentUser.uid;
  _anonSignIn ??= signInAnonymously(auth)
    .then((cred) => cred.user.uid)
    .finally(() => {
      _anonSignIn = null;
    });
  return _anonSignIn;
}
