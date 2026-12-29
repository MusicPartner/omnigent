// The answered `ask_user` question of native GitHub Copilot, rebuilt from its stored tool call.
// The counterpart of `omnigent/_fork/copilot_native_questions.py`, which writes the result.

import type { ClaudeQuestion } from "./askUserQuestion";

export const COPILOT_QUESTION_TOOL = "ask_user";

const ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: ";

type Json = Record<string, unknown>;

function record(source: unknown): Json | null {
  let value = source;
  if (typeof source === "string") {
    try {
      value = JSON.parse(source);
    } catch {
      return null;
    }
  }
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Json)
    : null;
}

/** The words of the choice behind `value`. */
function labelOf(field: Json, value: unknown): string {
  if (typeof value === "boolean") return value ? "Yes" : "No";
  const source = record(field.items) ?? field;
  const choices = source.oneOf ?? source.anyOf;
  const choice = Array.isArray(choices) ? choices.find((c) => record(c)?.const === value) : null;
  return String(record(choice)?.title ?? value);
}

/** The questions of the card and the answers by question, or `null` without a readable answer. */
export function answeredCopilotQuestion(
  args: Json,
  output: string,
): { questions: ClaudeQuestion[]; answers: Json } | null {
  const at = output.indexOf(ANSWERED);
  const values =
    at === -1 ? null : record(output.slice(at + ANSWERED.length, output.lastIndexOf("}") + 1));
  const isForm = "requestedSchema" in args;
  const properties = isForm
    ? record(record(args.requestedSchema)?.properties)
    : { answer: { type: "string" } };
  const message = isForm ? args.message : args.question;
  if (values === null || properties === null || typeof message !== "string") return null;

  const names = Object.keys(properties);
  const questions: ClaudeQuestion[] = [];
  const answers: Json = {};
  for (const name of names) {
    const field = record(properties[name]) ?? {};
    const title = field.title || (names.length > 1 ? name : "");
    // The live card's text: the two cards of one question are paired by it.
    const question = [message, title, field.description].filter(Boolean).join(" - ");
    questions.push({ question, options: [], multiSelect: field.type === "array" });
    const value = values[name];
    if (value === undefined) continue;
    answers[question] = Array.isArray(value)
      ? value.map((entry) => labelOf(field, entry))
      : labelOf(field, value);
  }
  return Object.keys(answers).length > 0 ? { questions, answers } : null;
}
