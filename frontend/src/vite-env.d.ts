/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_AUTHELIA_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
