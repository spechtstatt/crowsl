import { readFile } from "node:fs/promises";

const instructionsPath = "/run/crowsl-shared/AGENTS.md";

export default function (pi) {
  pi.on("before_agent_start", async (event) => {
    try {
      const instructions = await readFile(instructionsPath, "utf8");
      return { systemPrompt: `${event.systemPrompt}\n\n${instructions}` };
    } catch (error) {
      if (error?.code === "ENOENT") return;
      throw error;
    }
  });
}
