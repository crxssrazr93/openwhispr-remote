// Print the exact system prompt OpenWhispr sends for a template.
// Usage: node build.mjs <openwhispr src/helpers dir> <template.json>
import fs from "fs";
import path from "path";
import { pathToFileURL } from "url";
const [helpers, tplPath] = process.argv.slice(2);
const { compileTemplatePrompt } = await import(pathToFileURL(path.join(helpers, "templatePrompts.js")).href);
const t = JSON.parse(fs.readFileSync(tplPath, "utf8"));
process.stdout.write(compileTemplatePrompt(t, { isMeetingNote: true }));
