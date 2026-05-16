/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_WS_URL?: string;
  readonly VITE_CHAIN_ID?: string;
  readonly VITE_RPC_URL?: string;
  readonly VITE_EXCHANGE_ADDRESS?: string;
  readonly VITE_CTF_ADDRESS?: string;
  readonly VITE_USDC_ADDRESS?: string;
  readonly VITE_ADMIN_TOKEN?: string;
  readonly VITE_WALLET_CONNECT_PROJECT_ID?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
