import { describe, expect, it } from "vitest";

import { userInputElicitationKey } from "./askUserQuestion";
import type { ElicitationBlock } from "./blocks";
import type { ConversationItem } from "./conversationItems";
import { itemsToBlocks } from "./itemsToBlocks";

const ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: ";

function exchange(args: unknown, output: string): ConversationItem[] {
  const shared = { response_id: "resp_1", call_id: "c1", model: "copilot-native-ui" };
  return [
    {
      ...shared,
      id: "fc_1",
      type: "function_call",
      status: "completed",
      name: "ask_user",
      arguments: JSON.stringify(args),
    },
    { ...shared, id: "fco_1", type: "function_call_output", status: "completed", output },
  ] as unknown as ConversationItem[];
}

const FORM = {
  message: "Setup",
  requestedSchema: {
    properties: {
      color: { type: "string", title: "Color", oneOf: [{ const: "r", title: "Red" }] },
      tests: { type: "boolean", description: "Write tests?" },
      tags: { type: "array", items: { enum: ["a", "b"] } },
      note: { type: "string" },
    },
  },
};

describe("itemsToBlocks — GitHub Copilot's answered questions", () => {
  it.each([
    [
      "one question",
      { question: "Which color?", choices: ["Red", "Blue"] },
      { answer: "Red" },
      ["Which color?"],
      { "Which color?": "Red" },
    ],
    [
      "a form with a question left empty",
      FORM,
      { color: "r", tests: false, tags: ["a", "b"] },
      ["Setup - Color", "Setup - tests - Write tests?", "Setup - tags", "Setup - note"],
      {
        "Setup - Color": "Red",
        "Setup - tests - Write tests?": "No",
        "Setup - tags": ["a", "b"],
      },
    ],
    [
      "a form that came as text",
      { message: "Name", requestedSchema: '{"properties":{"name":{"type":"string"}}}' },
      { name: "x" },
      ["Name"],
      { Name: "x" },
    ],
  ])("rebuilds the card of %s", (_name, args, answer, questions, content) => {
    // Copilot puts words of its own around the reason of a hook.
    const output = `Denied by a hook: ${ANSWERED}${JSON.stringify(answer)}`;
    const [card, ...rest] = itemsToBlocks(exchange(args, output));
    expect(card).toMatchObject({
      type: "elicitation",
      status: "responded",
      response: { action: "accept", content },
    });
    // The key pairs this card with the live one, so the chat never shows both.
    expect(userInputElicitationKey(card as ElicitationBlock)).toBe(
      `questions:${JSON.stringify(questions)}`,
    );
    expect(rest.map((block) => block.type)).toEqual(["tool_group", "tool_result"]);
  });

  it.each([
    [{ question: "Which color?" }, "The user closed this question without an answer."],
    [{ question: "Which color?" }, `${ANSWERED}{cut`],
    [{ message: "No form" }, `${ANSWERED}{"answer":"x"}`],
    [{ message: "x", requestedSchema: { properties: null } }, `${ANSWERED}{"answer":"x"}`],
  ])("leaves a question without a readable answer as a tool row", (args, output) => {
    expect(itemsToBlocks(exchange(args, output)).map((block) => block.type)).toEqual([
      "tool_group",
      "tool_result",
    ]);
  });
});
