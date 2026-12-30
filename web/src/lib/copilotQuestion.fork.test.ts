import { describe, expect, it } from "vitest";

import { userInputElicitationKey } from "./askUserQuestion";
import type { ElicitationBlock } from "./blocks";
import type { ConversationItem } from "./conversationItems";
import { itemsToBlocks } from "./itemsToBlocks";

const ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: ";

function exchange(
  args: unknown,
  output: string,
  { tool = "ask_user", agent = "copilot-native-ui" } = {},
): ConversationItem[] {
  const shared = { response_id: "resp_1", call_id: "c1", model: agent };
  return [
    {
      ...shared,
      id: "fc_1",
      type: "function_call",
      status: "completed",
      name: tool,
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

  const CHOICE = { question: "Which color?", choices: ["Red", "Blue"] };
  const TWO = {
    questions: [
      { question: "Which color?", options: [{ label: "Red" }] },
      { question: "Which tags?", options: ["a", "b"], multiSelect: true },
      { question: "Never shown", options: [] },
    ],
  };
  const ANSWERS = { "Which color?": "Red", "Which tags?": ["a", "b"] };

  it.each([
    ["ask_user", CHOICE, "User selected: Red", { "Which color?": "Red" }, "copilot_"],
    ["ask_user", CHOICE, "User responded: a\nb", { "Which color?": "a\nb" }, "copilot_"],
    ["omnigent-ask_user_question", TWO, JSON.stringify({ answers: ANSWERS }), ANSWERS, "copilot_"],
    ["ask_user_question", TWO, JSON.stringify({ answers: ANSWERS }), ANSWERS, ""],
    ["omnigent__ask_user_question", TWO, JSON.stringify({ answers: ANSWERS }), ANSWERS, ""],
    ["mcp_omnigent_ask_user_question", TWO, JSON.stringify({ answers: ANSWERS }), ANSWERS, ""],
    ["mcp__omnigent__ask_user_question", TWO, JSON.stringify({ answers: ANSWERS }), ANSWERS, ""],
  ])("rebuilds the card of %s without a terminal (%#)", (tool, args, output, content, vendor) => {
    const [card] = itemsToBlocks(exchange(args, output, { tool, agent: "helper" }));
    expect(card).toMatchObject({ type: "elicitation", response: { action: "accept", content } });
    const { policyName } = card as ElicitationBlock;
    expect(vendor ? policyName.startsWith(vendor) : policyName === "").toBe(true);
    expect(userInputElicitationKey(card as ElicitationBlock)).toBe(
      `questions:${JSON.stringify(Object.keys(content))}`,
    );
  });

  it.each([
    ["ask_user", CHOICE, "User responded: No answer: The user dismissed the question."],
    // As chats before 0.27 have it.
    ["ask_user", CHOICE, "User responded: The user dismissed the question without answering."],
    ["ask_user", CHOICE, "User cancelled the request."],
    ["omnigent-ask_user_question", TWO, '{"result":"The user dismissed the question."}'],
    ["omnigent-ask_user_question", TWO, '{"answers":{}}'],
    ["omnigent-ask_user_question", {}, '{"answers":{"Which color?":"Red"}}'],
    ["other_tool", CHOICE, "User selected: Red"],
    // No person answered the tool of another server.
    ["example-ask_user_question", TWO, JSON.stringify({ answers: ANSWERS })],
    ["mcp__example__ask_user_question", TWO, JSON.stringify({ answers: ANSWERS })],
    ["not-omnigent-ask_user_question", TWO, JSON.stringify({ answers: ANSWERS })],
  ])("shows no card for %s without an answer (%#)", (tool, args, output) => {
    const blocks = itemsToBlocks(exchange(args, output, { tool, agent: "helper" }));
    expect(blocks.map((block) => block.type)).toEqual(["tool_group", "tool_result"]);
  });
});
