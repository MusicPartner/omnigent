/** The part of a form schema property that marks a secret. */
interface SecretMarker {
  type?: string;
  /** JSON Schema's marker for a value that is sent and never shown back, e.g. a token. */
  writeOnly?: boolean;
}

/** Input props that hide a `writeOnly` text field and keep browsers from saving it. */
export function secretInputProps(prop: SecretMarker): { type?: "password"; autoComplete?: "off" } {
  if (prop.writeOnly !== true) return {};
  const numeric = prop.type === "number" || prop.type === "integer";
  return numeric ? { autoComplete: "off" } : { type: "password", autoComplete: "off" };
}
