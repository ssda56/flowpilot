export interface HealthResponse {
  status: string;
  modes: {
    llm_provider: string;
    agent_mode: string;
    travel_mode: string;
    langfuse_enabled: boolean;
  };
  components: Record<string, string>;
}
