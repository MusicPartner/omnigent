// The answered question of GitHub Copilot or an ACP agent, rebuilt from its stored tool call.
// The counterparts that write the results: `omnigent/_fork/copilot_native_questions.py`
// (terminal), `omnigent/inner/copilot_sdk_session.py` (SDK), `inner/acp_question_tool.py` (ACP).

import type { ClaudeQuestion } from "./askUserQuestion";
import type { ElicitationBlock } from "./blocks";

const COPILOT_TOOL = "ask_user";
// Copilot's CLI joins server and tool with a hyphen; other agents have other forms.
const COPILOT_ACP_TOOL = "omnigent-ask_user_question";
// Omnigent's own tool as ACP agents name it, the `_TOOL_NAMES` of `inner/acp_question_tool.py`:
// the tool of another server can have an answer that no person gave.
const ACP_TOOLS: ReadonlySet<string> = new Set([
  "ask_user_question",
  COPILOT_ACP_TOOL,
  "omnigent__ask_user_question",
  "mcp_omnigent_ask_user_question",
  "mcp__omnigent__ask_user_question",
]);

const ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: ";
// Omnigent's reasons for a missing answer: "No answer: " opens each, but not in older chats.
const NO_ANSWER =
  "No answer: |The user dismissed the question without|The user could not be asked this question in|The user's client could not show these options|AskUserQuestion |Nobody is watching this session, so";
// Copilot's words around an answer.
const SDK_ANSWER = new RegExp(`^User (?:selected|responded): (?!${NO_ANSWER})([\\s\\S]+)$`);

type Json = Record<string, unknown>;

interface AnsweredQuestion {
  questions: ClaudeQuestion[];
  answers: Json;
}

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

function answeredByCopilot(args: Json, output: string): AnsweredQuestion | null {
  const at = output.indexOf(ANSWERED);
  const said = SDK_ANSWER.exec(output)?.[1];
  const values =
    at !== -1
      ? record(output.slice(at + ANSWERED.length, output.lastIndexOf("}") + 1))
      : said === undefined
        ? null
        : { answer: said };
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
  return { questions, answers };
}

function answeredOverAcp(args: Json, output: string): AnsweredQuestion | null {
  const answers = record(record(output)?.answers);
  if (answers === null || !Array.isArray(args.questions)) return null;
  // The live card leaves out a question without options (`server/ask_user_question.py`).
  const questions = args.questions.flatMap((entry): ClaudeQuestion[] => {
    const { question, options, multiSelect } = record(entry) ?? {};
    return typeof question === "string" && question && Array.isArray(options) && options.length > 0
      ? [{ question, options: [], multiSelect: multiSelect === true }]
      : [];
  });
  return { questions, answers };
}

/** What the card of an answered question adds to a rebuilt one; `null` without a readable answer. */
export function answeredCopilotQuestion(
  tool: string,
  args: Json,
  output: string,
):
  | (Pick<ElicitationBlock, "askUserQuestion" | "response"> &
      Partial<Pick<ElicitationBlock, "policyName">>)
  | null {
  const answered =
    tool === COPILOT_TOOL
      ? answeredByCopilot(args, output)
      : ACP_TOOLS.has(tool)
        ? answeredOverAcp(args, output)
        : null;
  if (answered === null || !answered.questions.some((q) => q.question in answered.answers)) {
    return null;
  }
  return {
    askUserQuestion: { questions: answered.questions },
    response: { action: "accept", content: answered.answers },
    // Names Copilot; the card of another agent keeps the name of the session's own.
    ...(tool === COPILOT_TOOL || tool === COPILOT_ACP_TOOL
      ? { policyName: "copilot_native_permission" }
      : {}),
  };
}
