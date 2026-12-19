// Centralized provider metadata (name, icon, color, type, placeholder, categories).
// Single source of truth for provider UI config across the app.
import type { ComponentType } from "react";
import { RiOpenaiFill, RiAnthropicFill, RiGeminiFill, RiGrokAiFill, RiImageAiFill } from "react-icons/ri";
import { SiOllama, SiDeepseek, SiVllm, SiLmstudio, SiHuggingface, SiApple, SiOpenrouter } from "react-icons/si";
import { TbApi } from "react-icons/tb";
import { FaStream } from "react-icons/fa";

export type ProviderType = "cloud" | "local";
export type ProviderCategory = "model" | "api" | "image";

export interface Provider {
  id: string;
  name: string;
  icon: ComponentType<{ className?: string; size?: number }>;
  color?: string; // tailwind text-*
  type?: ProviderType;
  placeholder?: string;
  requiresApiKey?: boolean;
  categories: ProviderCategory[];
}

export const PROVIDERS: Record<string, Provider> = {
  ollama: {
    id: "ollama", name: "Ollama", icon: SiOllama, color: "text-cyan-500",
    type: "local", placeholder: "http://localhost:11434",
    categories: ["model", "api"],
  },
  gguf: {
    id: "gguf", name: "GGUF", icon: SiHuggingface, color: "text-gray-500",
    categories: ["model"],
  },
  mlx: {
    id: "mlx", name: "MLX", icon: SiApple, color: "text-purple-500",
    categories: ["model"],
  },
  openai: {
    id: "openai", name: "OpenAI", icon: RiOpenaiFill, color: "text-green-500",
    type: "cloud", placeholder: "sk-...", requiresApiKey: true,
    categories: ["model", "api", "image"],
  },
  google: {
    id: "google", name: "Google Gemini", icon: RiGeminiFill, color: "text-blue-500",
    type: "cloud", placeholder: "AQ.... or AIza...", requiresApiKey: true,
    categories: ["model", "api", "image"],
  },
  anthropic: {
    id: "anthropic", name: "Anthropic (Claude)", icon: RiAnthropicFill, type: "cloud",
    placeholder: "sk-ant-...", requiresApiKey: true, categories: ["api"],
  },
  xai: {
    id: "xai", name: "Grok (SpaceXAI)", icon: RiGrokAiFill, type: "cloud",
    placeholder: "xai-...", requiresApiKey: true, categories: ["api"],
  },
  deepseek: {
    id: "deepseek", name: "DeepSeek", icon: SiDeepseek, type: "cloud",
    placeholder: "sk-...", requiresApiKey: true, categories: ["api"],
  },
  openrouter: {
    id: "openrouter", name: "OpenRouter", icon: SiOpenrouter, type: "cloud",
    placeholder: "sk-or-v1-...", requiresApiKey: true, categories: ["model", "api"],
  },
  vllm: {
    id: "vllm", name: "vLLM", icon: SiVllm, type: "local",
    placeholder: "http://localhost:8000", categories: ["api"],
  },
  lmstudio: {
    id: "lmstudio", name: "LM Studio", icon: SiLmstudio, type: "local",
    placeholder: "http://localhost:1234", categories: ["api"],
  },
  strata: {
    id: "strata", name: "Strata", icon: FaStream, color: "text-emerald-500",
    type: "local", placeholder: "http://127.0.0.1:8080/v1", categories: ["model", "api"],
  },
  custom_api: {
    id: "custom_api", name: "Custom API", icon: TbApi, color: "text-orange-500",
    type: "local", placeholder: "https://provider.example/v1",
    categories: ["model", "api"],
  },
  comfyui: {
    id: "comfyui", name: "Image-Gen", icon: RiImageAiFill, categories: ["image"],
  },
};

export const byCategory = (c: ProviderCategory): Provider[] =>
  Object.values(PROVIDERS).filter((p) => p.categories.includes(c));

export const MODEL_PROVIDERS: Provider[] = byCategory("model");
export const API_PROVIDERS: Provider[] = byCategory("api");

// Standardized to match backend provider names
export const PROVIDER_MAPPING = {
  'openai': 'openai',
  'google': 'google',
  'gemini': 'google',
  'ollama': 'ollama',
  'gguf': 'gguf',
  'mlx': 'mlx',
  'custom_api': 'custom_api',
  'openrouter': 'openrouter',
  'strata': 'strata',
} as const;

export const PROVIDERS_REQUIRING_API_KEY = [
  'openai',
  'google',
  'custom_api',
  'openrouter',
] as const;

export type ProviderId = keyof typeof PROVIDER_MAPPING;
