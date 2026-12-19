import { useState, useEffect } from "react";
import { addApiKey, deleteApiKey, getApiKey, listApiKeys, testApiKey } from "@/utils/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { notifyModelsChanged } from "@/features/models/modelEvents";
import { PROVIDERS, Provider } from "@/utils/modelProviders";
import { Wifi, WifiOff, RefreshCw, Key, Save, Trash2 } from "lucide-react";

export function ApiKeysTab() {
  const [selectedProvider, setSelectedProvider] = useState("openai");
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [modelName, setModelName] = useState("");
  const [visionEnabled, setVisionEnabled] = useState(false);
  const [connectionStatus, setConnectionStatus] = useState<"connected" | "disconnected" | "testing">("disconnected");
  const [isTesting, setIsTesting] = useState(false);
  const [storedApiKeys, setStoredApiKeys] = useState<Record<string, boolean>>({});
  const [isLoadingApiKeys, setIsLoadingApiKeys] = useState(false);

  // Provider configuration - sourced from centralized PROVIDERS (canonical icons)
  const providerOrder = ["openai", "google", "anthropic", "xai", "deepseek", "openrouter", "vllm", "strata", "lmstudio", "ollama", "custom_api"];
  const providers = providerOrder
    .map((id) => PROVIDERS[id])
    .filter((p): p is Provider => !!p)
    .map((p) => ({
      id: p.id,
      name: p.name,
      icon: p.icon,
      type: p.type,
      placeholder: p.placeholder,
    }));

  // Load last used URL from localStorage for local providers
  const loadLastUsedUrl = (providerId: string) => {
    if (providers.find(p => p.id === providerId)?.type === "local") {
      const lastUrl = localStorage.getItem(`last_url_${providerId}`);
      if (lastUrl) {
        if (providerId === "custom_api" || providerId === "strata") setBaseUrl(lastUrl);
        else setApiKey(lastUrl);
      }
    }
  };

  // Save last used URL to localStorage for local providers
  const saveLastUsedUrl = (providerId: string, url: string) => {
    if (providers.find(p => p.id === providerId)?.type === "local") {
      localStorage.setItem(`last_url_${providerId}`, url);
    }
  };

  // Fetch stored API keys on component mount
  useEffect(() => {
    const fetchStoredKeys = async () => {
      setIsLoadingApiKeys(true);
      try {
        const keys = await listApiKeys();
        const keysMap: Record<string, boolean> = {};
        keys.forEach((key: any) => {
          keysMap[key.provider] = true;
        });
        setStoredApiKeys(keysMap);

        // Set initial connection status based on stored keys
        const initialStatus = keysMap[selectedProvider] ? "connected" : "disconnected";
        setConnectionStatus(initialStatus as "connected" | "disconnected");
      } catch (error: any) {
        console.error("Failed to load API keys:", error);
        toast.error("Failed to load saved API keys");
      } finally {
        setIsLoadingApiKeys(false);
      }
    };

    fetchStoredKeys();
  }, [selectedProvider]);

  // Update connection status when provider changes
  useEffect(() => {
    const isConfigured = storedApiKeys[selectedProvider];
    setConnectionStatus(isConfigured ? "connected" : "disconnected");
    setApiKey("");
    setBaseUrl("");
    setModelName("");
    setVisionEnabled(false);
    // Load last used URL for local providers
    loadLastUsedUrl(selectedProvider);
    if ((selectedProvider === "custom_api" || selectedProvider === "strata") && isConfigured) {
      getApiKey(selectedProvider).then((config) => {
        setBaseUrl(config.base_url || "");
        setModelName(config.model || "");
        setVisionEnabled(!!config.vision_enabled);
      }).catch(() => {});
    }
  }, [selectedProvider, storedApiKeys]);

  // Validate API key or URL before saving
  const validateInput = (providerId: string, input: string): { isValid: boolean; error?: string } => {
    const provider = providers.find(p => p.id === providerId);
    if (!provider) return { isValid: false, error: "Unknown provider" };

    const trimmedInput = input.trim();
    if (!trimmedInput) {
      return { isValid: false, error: `${provider.type === "local" ? "Server URL" : "API key"} is required` };
    }

    if (providerId === "custom_api") {
      try {
        const url = new URL(trimmedInput.startsWith("http") ? trimmedInput : `http://${trimmedInput}`);
        if (!["http:", "https:"].includes(url.protocol)) return { isValid: false, error: "URL must use http:// or https:// protocol" };
      } catch {
        return { isValid: false, error: "Please enter a valid Custom API URL" };
      }
      return { isValid: true };
    }

    // Local provider URL validation
    if (provider.type === "local") {
      // Basic URL validation
      try {
        const url = new URL(trimmedInput.startsWith("http") ? trimmedInput : `http://${trimmedInput}`);
        if (!["http:", "https:"].includes(url.protocol)) {
          return { isValid: false, error: "URL must use http:// or https:// protocol" };
        }
        // Check for localhost or private IP (basic security)
        const hostname = url.hostname;
        if (!hostname.match(/^(localhost|127\.0\.0\.1|192\.168\.|10\.|172\.(1[6-9]|2[0-9]|3[0-1])\.)/) &&
            !hostname.match(/^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/)) {
          return { isValid: false, error: "Please enter a valid server URL" };
        }
        return { isValid: true };
      } catch {
        return { isValid: false, error: "Please enter a valid URL (e.g., http://localhost:1234)" };
      }
    }

    // Cloud provider API key validation
    if (providerId === "openai" && !trimmedInput.startsWith("sk-")) {
      return { isValid: false, error: "OpenAI API keys should start with 'sk-'" };
    }
    // Google issues two key shapes: legacy `AIza` traffic strings and the `AQ.` auth tokens the
    // current genai SDK uses. Requiring `AIza` made a valid new key impossible to save.
    if (providerId === "google" && !trimmedInput.startsWith("AIza") && !trimmedInput.startsWith("AQ.")) {
      return { isValid: false, error: "Google API keys should start with 'AIza' or 'AQ.'" };
    }

    return { isValid: true };
  };

  // Save API key to backend
  const handleSaveApiKey = async () => {
    if (selectedProvider === "custom_api") {
      const urlValidation = validateInput(selectedProvider, baseUrl);
      if (!urlValidation.isValid || !modelName.trim()) {
        toast.error(urlValidation.error || "Custom API model is required");
        return;
      }
    }
    if (selectedProvider === "strata") {
      try {
        const u = new URL(baseUrl.trim().startsWith("http") ? baseUrl.trim() : `http://${baseUrl.trim()}`);
        if (!["http:", "https:"].includes(u.protocol)) throw new Error();
      } catch {
        toast.error("Please enter a valid Strata URL (e.g. http://127.0.0.1:8080/v1)");
        return;
      }
    }
    const validation = selectedProvider === "custom_api"
      ? { isValid: !!apiKey.trim(), error: "Custom API key is required" }
      : selectedProvider === "strata"
      ? { isValid: true }
      : validateInput(selectedProvider, apiKey);
    if (!validation.isValid) {
      toast.error(validation.error || `Please enter a valid ${currentProvider?.type === "local" ? "server URL" : "API key"} for ${currentProvider?.name}`);
      return;
    }

    try {
      await addApiKey(selectedProvider, apiKey, selectedProvider === "custom_api" || selectedProvider === "strata" ? baseUrl : undefined, selectedProvider === "custom_api" ? modelName : undefined, visionEnabled);
      setStoredApiKeys(prev => ({ ...prev, [selectedProvider]: true }));

      // Save last used URL for local providers
      if (currentProvider?.type === "local") {
        saveLastUsedUrl(selectedProvider, selectedProvider === "custom_api" || selectedProvider === "strata" ? baseUrl : apiKey);
      }

      setApiKey(""); // Clear input
      setConnectionStatus("connected");
      notifyModelsChanged();
      toast.success(`${currentProvider?.name} ${currentProvider?.type === "local" ? "server URL" : "API key"} saved successfully!`);
    } catch (error: any) {
      console.error(`Failed to save ${selectedProvider} API key:`, error);
      if (error.status === 403) {
        toast.error("Please login to save API keys securely");
      } else {
        toast.error(`Failed to save ${currentProvider?.name} ${currentProvider?.type === "local" ? "server URL" : "API key"}`);
      }
    }
  };

  // Delete API key from backend
  const handleDeleteApiKey = async () => {
    try {
      await deleteApiKey(selectedProvider);
      setStoredApiKeys(prev => {
        const newKeys = { ...prev };
        delete newKeys[selectedProvider];
        return newKeys;
      });
      setConnectionStatus("disconnected");
      setApiKey("");
      notifyModelsChanged();
      toast.success(`${providers.find(p => p.id === selectedProvider)?.name} API key deleted successfully!`);
    } catch (error: any) {
      console.error(`Failed to delete ${selectedProvider} API key:`, error);
      if (error.status === 403) {
        toast.error("Please login to manage API keys");
      } else {
        toast.error(`Failed to delete ${providers.find(p => p.id === selectedProvider)?.name} API key`);
      }
    }
  };

  // Test connection for selected provider
  const testConnection = async () => {
    if (selectedProvider === "custom_api" && (!baseUrl.trim() || !modelName.trim())) {
      toast.error("Custom API URL and model name are required to test");
      return;
    }
    if (selectedProvider === "strata" && !isConfigured && !baseUrl.trim()) {
      toast.error("Please enter the Strata server URL to test");
      return;
    }
    // If not configured and no API key entered, show error
    if (!isConfigured && !apiKey?.trim() && !(selectedProvider === "strata" && baseUrl.trim())) {
      toast.error(`Please enter a ${currentProvider?.type === "local" ? "server URL" : "API key"} for ${currentProvider?.name} to test`);
      return;
    }

    // Validate input first if we have one
    if (!isConfigured && apiKey) {
      const validation = validateInput(selectedProvider, apiKey);
      if (!validation.isValid) {
        toast.error(validation.error || `Please enter a valid ${currentProvider?.type === "local" ? "server URL" : "API key"} for ${currentProvider?.name}`);
        return;
      }
    }

    setIsTesting(true);
    setConnectionStatus("testing");

    try {
      // Save the key so connection testing can use it
      if (!isConfigured && (apiKey || (selectedProvider === "strata" && baseUrl.trim()))) {
        // Save the API key/URL first
        await addApiKey(selectedProvider, apiKey, selectedProvider === "custom_api" || selectedProvider === "strata" ? baseUrl : undefined, selectedProvider === "custom_api" ? modelName : undefined, visionEnabled);
        // Save last used URL for local providers
        if (currentProvider?.type === "local") {
          saveLastUsedUrl(selectedProvider, selectedProvider === "custom_api" || selectedProvider === "strata" ? baseUrl : apiKey);
        }
        // Update state to reflect it's now configured
        setStoredApiKeys(prev => ({ ...prev, [selectedProvider]: true }));
      }

      // Use the new test endpoint
      const testResult = await testApiKey(selectedProvider);

      if (testResult.valid) {
        setConnectionStatus("connected");
        toast.success(`Successfully connected to ${currentProvider?.name}! ${testResult.message}`);
      } else {
        setConnectionStatus("disconnected");
        toast.error(`Connection failed: ${testResult.message}`);

        // If we just saved it for testing and it failed, delete it
        if (!isConfigured && apiKey) {
          try {
            await deleteApiKey(selectedProvider);
            setStoredApiKeys(prev => {
              const newKeys = { ...prev };
              delete newKeys[selectedProvider];
              return newKeys;
            });
          } catch {
            // Ignore deletion errors
          }
        }
      }
    } catch (error: any) {
      setConnectionStatus("disconnected");

      // More specific error messages
      if (error.message?.includes("Invalid") || error.message?.includes("API key") || error.message?.includes("authentication") ||
          error.message?.includes("401") || error.message?.includes("403")) {
        toast.error(`Invalid ${currentProvider?.type === "local" ? "server URL or connection failed" : "API key"} for ${currentProvider?.name}`);
      } else if (error.message?.includes("network") || error.message?.includes("timeout") || error.message?.includes("fetch")) {
        toast.error(`Network error: Could not connect to ${currentProvider?.name}. Check your connection.`);
      } else if (error.message?.includes("URL") || error.message?.includes("http")) {
        toast.error(`Invalid server URL for ${currentProvider?.name}. Please check the URL format.`);
      } else if (error.message?.includes("404") || error.message?.includes("not found")) {
        toast.error(`No ${currentProvider?.type === "local" ? "server URL" : "API key"} configured for ${currentProvider?.name}`);
      } else {
        toast.error(`Failed to connect to ${currentProvider?.name}: ${error.message || "Unknown error"}`);
      }

      // If we just saved it for testing and it failed, delete it
      if (!isConfigured && apiKey) {
        try {
          await deleteApiKey(selectedProvider);
          setStoredApiKeys(prev => {
            const newKeys = { ...prev };
            delete newKeys[selectedProvider];
            return newKeys;
          });
        } catch {
          // Ignore deletion errors
        }
      }
    } finally {
      setIsTesting(false);
    }
  };

  // Get current provider info
  const currentProvider = providers.find(p => p.id === selectedProvider);
  const isConfigured = storedApiKeys[selectedProvider];

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader className="pb-4">
          <CardTitle className="text-base flex items-center gap-2">
            <Key className="h-4 w-4" />
            API Key Management
          </CardTitle>
          <CardDescription>
            Configure API keys for cloud AI providers.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {isLoadingApiKeys ? (
            <div className="text-center py-8 text-zinc-500 dark:text-zinc-400">
              <div className="text-sm">Loading API keys...</div>
            </div>
          ) : (
            <div className="space-y-4">
              {/* Provider Selection */}
              <div className="space-y-2">
                <Select value={selectedProvider} onValueChange={setSelectedProvider}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {providers.map((provider) => {
                      const isConfigured = storedApiKeys[provider.id];

                      return (
                        <SelectItem key={provider.id} value={provider.id}>
                          <div className="flex items-center gap-2 w-full">
                            <provider.icon className="h-4 w-4" />
                            <span className="flex-1">{provider.name}</span>
                            {isConfigured ? (
                              <Wifi className="h-3 w-3 text-green-500" />
                            ) : (
                              <WifiOff className="h-3 w-3 text-red-500/50" />
                            )}
                          </div>
                        </SelectItem>
                      );
                    })}
                  </SelectContent>
                </Select>
              </div>

              {/* Provider Status and Controls */}
              <div className="space-y-3 p-4 rounded-3xl bg-gradient-to-r from-neutral-50 to-neutral-100 dark:from-neutral-900 dark:to-neutral-800 border-neutral-200 dark:border-neutral-700">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    {currentProvider && <currentProvider.icon className="h-5 w-5" />}
                    <div>
                      <div className="font-medium text-sm">{currentProvider?.name}</div>
                      <div className="flex items-center gap-2 mt-1">
                        {isTesting ? (
                          <Badge variant="secondary" className="text-xs">
                            <RefreshCw className="h-3 w-3 mr-1 animate-spin" />
                            Testing...
                          </Badge>
                        ) : (
                          <Badge
                            variant={connectionStatus === "connected" ? "default" : "secondary"}
                            className="text-xs"
                          >
                            {connectionStatus === "connected" ? (
                              <Wifi className="h-3 w-3 mr-1" />
                            ) : (
                              <WifiOff className="h-3 w-3 mr-1" />
                            )}
                            {connectionStatus}
                          </Badge>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={testConnection}
                      disabled={isTesting}
                      className="text-xs"
                    >
                      Test
                    </Button>

                    {isConfigured && selectedProvider !== "custom_api" && selectedProvider !== "strata" ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={handleDeleteApiKey}
                        className="h-8 w-8 p-0 text-red-500 hover:text-red-700 hover:bg-red-50 dark:hover:bg-red-950"
                        title="Delete API key"
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    ) : (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={handleSaveApiKey}
                        disabled={!apiKey?.trim() && !(selectedProvider === "strata" && baseUrl.trim())}
                        className="h-8 w-8 p-0 text-green-500 hover:text-green-700 hover:bg-green-50 dark:hover:bg-green-950"
                        title="Save API key"
                      >
                        <Save className="h-4 w-4" />
                      </Button>
                    )}
                  </div>
                </div>

                {!isConfigured || selectedProvider === "custom_api" || selectedProvider === "strata" ? (
                  <div className="space-y-2">
                    {selectedProvider === "strata" && <>
                      <Label htmlFor="strata-url" className="text-sm">Server URL</Label>
                      <Input id="strata-url" type="text" placeholder="http://127.0.0.1:8080/v1" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} className="text-sm" />
                    </>}
                    {selectedProvider === "custom_api" && <>
                      <Label htmlFor="custom-api-url" className="text-sm">Provider URL</Label>
                      <Input id="custom-api-url" type="text" placeholder="https://provider.example/v1" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} className="text-sm" />
                      <Label htmlFor="custom-api-model" className="text-sm">Model name</Label>
                      <Input id="custom-api-model" type="text" placeholder="e.g. Qwen3.8-27B" value={modelName} onChange={(e) => setModelName(e.target.value)} className="text-sm" />
                      <label className="flex items-center gap-2 text-sm">
                        <Checkbox checked={visionEnabled} onCheckedChange={(checked) => setVisionEnabled(checked === true)} />
                        <span>Supports vision</span>
                      </label>
                    </>}
                    <Label htmlFor="api-key-input" className="text-sm">
                      {selectedProvider === "custom_api" ? "API Key" : selectedProvider === "strata" ? "API Key (optional)" : currentProvider?.type === "local" ? "Server URL" : "API Key"}
                    </Label>
                    <Input
                      id="api-key-input"
                      type={currentProvider?.type === "local" && selectedProvider !== "custom_api" && selectedProvider !== "strata" ? "text" : "password"}
                      placeholder={selectedProvider === "strata" ? "leave blank if Strata has no API key" : selectedProvider === "custom_api" ? "api_key..." : currentProvider?.placeholder}
                      value={apiKey}
                      onChange={(e) => setApiKey(e.target.value)}
                      className="text-sm"
                    />
                    <div className="text-xs text-zinc-500/70 dark:text-zinc-400/70">
                      {selectedProvider === "strata"
                        ? "Sends Authorization: Bearer <API key> to http://127.0.0.1:8080/v1. Leave the key blank if Strata runs without one."
                        : selectedProvider === "custom_api"
                        ? "Requests use the OpenAI-compatible /chat/completions endpoint."
                        : currentProvider?.type === "local"
                        ? "Enter the server URL (e.g., http://localhost:11434, http://{server_ip}:11434)"
                        : "Your API key is stored securely and encrypted."}
                    </div>
                    {selectedProvider === "ollama"}
                  </div>
                ) : (
                  <div className="text-xs text-zinc-500 dark:text-zinc-400">
                    {currentProvider?.type === "local"
                      ? "Server URL is configured."
                      : "API key is configured and stored securely."}
                  </div>
                )}
              </div>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
