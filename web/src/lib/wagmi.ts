import { getDefaultConfig } from "@rainbow-me/rainbowkit";
import { arbitrum, arbitrumSepolia, hardhat } from "wagmi/chains";
import { http } from "viem";

const projectId = import.meta.env.VITE_WALLET_CONNECT_PROJECT_ID || "demo";
const chainId = Number(import.meta.env.VITE_CHAIN_ID || "31337");
const rpcUrl = import.meta.env.VITE_RPC_URL || "http://localhost:8545";

const chainMap = {
  31337: hardhat,
  42161: arbitrum,
  421614: arbitrumSepolia,
};
const targetChain = chainMap[chainId as keyof typeof chainMap] || hardhat;

export const wagmiConfig = getDefaultConfig({
  appName: "CTF CLOB",
  projectId,
  chains: [targetChain],
  transports: { [targetChain.id]: http(rpcUrl) },
  ssr: false,
});

export const CHAIN_ID = chainId;
export const RPC_URL = rpcUrl;
