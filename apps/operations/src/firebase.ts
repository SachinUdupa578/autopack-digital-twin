/// <reference types="vite/client" />

import { getApps, initializeApp } from "firebase/app";
import { getAuth, connectAuthEmulator } from "firebase/auth";

const required = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

const missing = Object.entries(required)
  .filter(([, value]) => !value)
  .map(([key]) => key);

if (missing.length > 0) {
  throw new Error(
    `Firebase configuration is incomplete. Missing: ${missing.join(", ")}`
  );
}

// In production, project must be autopack-production-scheduling
if (import.meta.env.PROD && required.projectId !== "autopack-production-scheduling") {
  throw new Error(
    `Production build must use project 'autopack-production-scheduling', got '${required.projectId}'.`
  );
}

// In development, project must be either autopack-demo or autopack-production-scheduling
const allowedProjects = new Set(["autopack-demo", "autopack-production-scheduling"]);
if (!allowedProjects.has(required.projectId)) {
  throw new Error(`Unexpected Firebase project configuration: '${required.projectId}'.`);
}

const appName = "autopack-operations";

const app =
  getApps().find((existing) => existing.name === appName) ??
  initializeApp(required, appName);

export const auth = getAuth(app);

// Explicit emulator configuration only: no hostname-based automatic fallback
const emulatorHost = import.meta.env.VITE_FIREBASE_AUTH_EMULATOR_URL;

if (import.meta.env.PROD && emulatorHost) {
  throw new Error("Emulator connection is forbidden in production builds.");
}

if (!import.meta.env.PROD && emulatorHost && !(auth as any)._emulatorConfig) {
  try {
    connectAuthEmulator(auth, emulatorHost, { disableWarnings: true });
  } catch {
    // Emulator already connected
  }
}

export { app as firebaseApp };
