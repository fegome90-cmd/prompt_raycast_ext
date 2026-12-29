import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { open, realpath } from "node:fs/promises";
import { dirname, isAbsolute, join } from "node:path";

export const CATEGORY_NAMES = [
  "Auditoría",
  "Investigación",
  "Orquestación",
  "Verificación",
  "Pruebas",
  "Documentación",
] as const;
const MAX_CATALOG_BYTES = 2 * 1024 * 1024;
const MAX_MANIFEST_BYTES = 256 * 1024;
const SHA = /^[0-9a-f]{64}$/;
const CATALOG_FILENAME = /^[A-Za-z0-9_-]+\.catalog\.json$/;

type PrivateSource = Readonly<{
  kind: "chatgpt-direct-message";
  messageId: string;
  roomId: string;
  sentAt: string;
  sha256: string;
}>;
type Category = Readonly<{ id: string; name: string; order: number }>;
export type PrivatePrompt = Readonly<{
  id: string;
  title: string;
  description: string;
  body: string;
  categoryId: string;
}>;
export type PrivateCatalog = Readonly<{
  source: PrivateSource;
  manifestSha256: string;
  catalogSha256: string;
  categories: readonly Category[];
  prompts: readonly PrivatePrompt[];
}>;

function check(condition: unknown, code: string): asserts condition {
  if (!condition) throw new Error(code);
}
function record(value: unknown, code: string): Record<string, unknown> {
  check(typeof value === "object" && value !== null && !Array.isArray(value), code);
  return value as Record<string, unknown>;
}
function text(value: unknown, max: number, code: string): string {
  check(typeof value === "string" && value.length > 0 && value.length <= max, code);
  return value;
}
function digest(value: unknown, code: string): string {
  check(typeof value === "string" && SHA.test(value), code);
  return value;
}
function array(value: unknown, code: string): unknown[] {
  check(Array.isArray(value), code);
  return value;
}
function unique(values: readonly (string | number)[], code: string): void {
  check(new Set(values).size === values.length, code);
}
function sha256(bytes: Buffer | string): string {
  return createHash("sha256").update(bytes).digest("hex");
}
function json(bytes: Buffer, max: number, code: string): Record<string, unknown> {
  check(Buffer.isBuffer(bytes) && bytes.length > 0 && bytes.length <= max, code);
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    throw new Error(code);
  }
  return record(parsed, code);
}

// A private message reference and the owner's independently supplied manifest digest,
// not a made-up Git commit nor a publication state. Legacy export metadata is not authority.
function parseProvenance(bytes: Buffer, expectedManifestSha256: string) {
  digest(expectedManifestSha256, "invalid_manifest_pin");
  check(bytes.length > 0 && bytes.length <= MAX_MANIFEST_BYTES, "invalid_manifest_bytes");
  check(sha256(bytes) === expectedManifestSha256, "manifest_digest_mismatch");
  const m = json(bytes, MAX_MANIFEST_BYTES, "invalid_manifest_json");
  check(m.provisional === true && m.source_type === "existing_chatgpt_direct_message", "invalid_source_type");
  const source: PrivateSource = Object.freeze({
    kind: "chatgpt-direct-message",
    messageId: text(m.source_message_id, 128, "invalid_source_reference"),
    roomId: text(m.source_room_id, 128, "invalid_source_reference"),
    sentAt: text(m.source_timestamp, 64, "invalid_source_reference"),
    sha256: digest(m.source_message_sha256, "invalid_source_digest"),
  });
  check(Number.isFinite(Date.parse(source.sentAt)), "invalid_source_timestamp");
  const catalogFilename = text(m.catalog_filename, 200, "invalid_catalog_filename");
  check(CATALOG_FILENAME.test(catalogFilename), "invalid_catalog_filename");
  const catalogBytes = m.catalog_bytes;
  check(
    typeof catalogBytes === "number" &&
      Number.isSafeInteger(catalogBytes) &&
      catalogBytes > 0 &&
      catalogBytes <= MAX_CATALOG_BYTES,
    "invalid_catalog_size",
  );
  return {
    source,
    catalogFilename,
    catalogBytes,
    catalogSha256: digest(m.catalog_sha256, "invalid_catalog_digest"),
    entries: array(m.entries, "invalid_provenance_entries"),
  };
}

function decodeCatalog(
  bytes: Buffer,
  manifest: ReturnType<typeof parseProvenance>,
  expectedManifestSha256: string,
): PrivateCatalog {
  check(bytes.length === manifest.catalogBytes && sha256(bytes) === manifest.catalogSha256, "catalog_digest_mismatch");
  const raw = json(bytes, MAX_CATALOG_BYTES, "invalid_catalog_json");
  check(raw.schema === "prompt-library.catalog.v1", "invalid_catalog_schema");
  const categories = array(raw.categories, "invalid_categories").map((value): Category => {
    const c = record(value, "invalid_category");
    const name = text(c.name, 100, "invalid_category_name");
    check((CATEGORY_NAMES as readonly string[]).includes(name), "category_taxonomy_mismatch");
    const order = c.order;
    check(typeof order === "number" && Number.isSafeInteger(order) && order >= 0, "invalid_category_order");
    return Object.freeze({ id: text(c.id, 128, "invalid_category_id"), name, order });
  });
  check(categories.length === CATEGORY_NAMES.length, "category_taxonomy_mismatch");
  unique(
    categories.map((c) => c.name),
    "category_taxonomy_mismatch",
  );
  unique(
    categories.map((c) => c.id),
    "duplicate_category_id",
  );
  unique(
    categories.map((c) => c.order),
    "duplicate_category_order",
  );
  const categoryIds = new Set(categories.map((c) => c.id));
  const prompts = array(raw.prompts, "invalid_prompts").map((value): PrivatePrompt => {
    const p = record(value, "invalid_prompt");
    const categoryId = text(p.categoryId, 128, "invalid_prompt_category");
    check(categoryIds.has(categoryId), "invalid_prompt_category");
    check(typeof p.description === "string" && p.description.length <= 500, "invalid_prompt_description");
    const body = text(p.body, MAX_CATALOG_BYTES, "invalid_prompt_body");
    check(
      new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(Buffer.from(body)) === body,
      "invalid_body_unicode",
    );
    // Only the exact template is exposed. No variable rendering, risk rating, status or DB identity.
    return Object.freeze({
      id: text(p.id, 128, "invalid_prompt_id"),
      categoryId,
      title: text(p.title, 200, "invalid_prompt_title"),
      description: p.description,
      body,
    });
  });
  check(prompts.length > 0 && prompts.length === manifest.entries.length, "provenance_count_mismatch");
  unique(
    prompts.map((p) => p.id),
    "duplicate_prompt_id",
  );
  for (let i = 0; i < prompts.length; i++) {
    const p = prompts[i];
    const e = record(manifest.entries[i], "invalid_provenance_entry");
    check(
      e.id === p.id &&
        e.category_id === p.categoryId &&
        e.title === p.title &&
        e.source_ordinal === i + 1 &&
        e.body_bytes === Buffer.byteLength(p.body, "utf8") &&
        e.body_sha256 === sha256(p.body) &&
        e.terminal_lf === p.body.endsWith("\n"),
      "prompt_provenance_mismatch",
    );
  }
  return Object.freeze({
    source: manifest.source,
    manifestSha256: expectedManifestSha256,
    catalogSha256: manifest.catalogSha256,
    categories: Object.freeze(categories.sort((a, b) => a.order - b.order)),
    prompts: Object.freeze(prompts),
  });
}

export function loadPrivateCatalog(
  provenanceBytes: Buffer,
  catalogBytes: Buffer,
  expectedManifestSha256: string,
): PrivateCatalog {
  return decodeCatalog(catalogBytes, parseProvenance(provenanceBytes, expectedManifestSha256), expectedManifestSha256);
}

async function readBoundedFile(file: string, limit: number): Promise<Buffer> {
  const handle = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const stat = await handle.stat();
    check(stat.isFile() && stat.size > 0 && stat.size <= limit, "invalid_local_file");
    const buffer = Buffer.alloc(stat.size + 1);
    let offset = 0;
    while (offset < buffer.length) {
      const { bytesRead } = await handle.read(buffer, offset, buffer.length - offset, offset);
      if (bytesRead === 0) break;
      offset += bytesRead;
    }
    check(offset === stat.size, "local_file_size_changed");
    return buffer.subarray(0, offset);
  } finally {
    await handle.close();
  }
}

// Read only the selected provenance file, then its validated sibling. Nothing is cached or written.
export async function readPrivateCatalog(
  manifestPath: string,
  expectedManifestSha256: string,
): Promise<PrivateCatalog> {
  digest(expectedManifestSha256, "invalid_manifest_pin");
  check(isAbsolute(manifestPath), "invalid_manifest_path");
  const resolvedManifest = await realpath(manifestPath);
  const provenance = await readBoundedFile(resolvedManifest, MAX_MANIFEST_BYTES);
  const manifest = parseProvenance(provenance, expectedManifestSha256);
  const resolvedCatalog = await realpath(join(dirname(resolvedManifest), manifest.catalogFilename));
  check(dirname(resolvedCatalog) === dirname(resolvedManifest), "catalog_not_sibling");
  const catalog = await readBoundedFile(resolvedCatalog, manifest.catalogBytes);
  return decodeCatalog(catalog, manifest, expectedManifestSha256);
}

// Preview as literal text (even if the prompt contains Markdown fences or links).
// Copy and Paste always receive the unwrapped original body.
export function literalPreview(body: string): string {
  let longest = 2;
  const mark = String.fromCharCode(96);
  for (const match of body.matchAll(new RegExp(mark + "+", "g"))) {
    longest = Math.max(longest, match[0].length);
  }
  const fence = mark.repeat(longest + 1);
  return fence + "text\n" + body + (body.endsWith("\n") ? "" : "\n") + fence;
}
