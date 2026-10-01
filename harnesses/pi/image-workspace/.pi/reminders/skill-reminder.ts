/**
 * Remind vulnharness agents to check skills at task start and periodically.
 *
 * Pi loads skills by reading SKILL.md files when the task matches a skill
 * description. In unattended vulnharness runs, one assistant turn may contain a
 * long tool loop, so this reminder counts tool results rather than turns.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const DEFAULT_THRESHOLD = 30;
const DEFAULT_SKILL_FILE_NAMES = ["SKILL.md"];

type BranchEntry = {
	id?: string;
	role?: string;
	type?: string;
	message?: { role?: string };
};

function parsePositiveInt(value: string | undefined, fallback: number): number {
	if (!value) return fallback;
	const parsed = Number.parseInt(value, 10);
	return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

function parseList(value: string | undefined, fallback: string[]): Set<string> {
	const items = (value ?? fallback.join(","))
		.split(",")
		.map((item) => item.trim())
		.filter(Boolean);
	return new Set(items);
}

function getInputPath(input: unknown): string {
	if (!input || typeof input !== "object") return "";
	const record = input as { path?: unknown; file_path?: unknown };
	const filePath = record.path ?? record.file_path;
	return typeof filePath === "string" ? filePath : "";
}

function basename(filePath: string): string {
	return filePath.split(/[\\/]/).filter(Boolean).pop() ?? "";
}

function isSkillRead(
	event: { toolName: string; isError?: boolean; input?: unknown },
	skillFileNames: Set<string>,
): boolean {
	if (event.toolName !== "read" || event.isError) return false;
	return skillFileNames.has(basename(getInputPath(event.input)));
}

function getRole(entry: BranchEntry | undefined): string | undefined {
	return entry?.message?.role ?? entry?.role;
}

function getLastUserEntryKey(branch: BranchEntry[]): string | undefined {
	const index = branch.length - 1;
	const entry = branch[index];
	if (getRole(entry) !== "user") return undefined;
	return entry?.id ?? `user-${index}`;
}

export default function (pi: ExtensionAPI) {
	const threshold = parsePositiveInt(
		process.env.VULNHARNESS_SKILL_REMINDER_TOOL_THRESHOLD,
		DEFAULT_THRESHOLD,
	);
	const skillFileNames = parseList(
		process.env.VULNHARNESS_SKILL_FILE_NAMES,
		DEFAULT_SKILL_FILE_NAMES,
	);
	let toolResultsSinceSkill = 0;
	let lastRemindedUserEntryKey: string | undefined;

	pi.on("tool_result", async (event) => {
		if (isSkillRead(event, skillFileNames)) {
			toolResultsSinceSkill = 0;
			return;
		}

		toolResultsSinceSkill++;
	});

	return [
		{
			on: "message_end",
			when: ({ branch }) => {
				const userEntryKey = getLastUserEntryKey(branch as BranchEntry[]);
				if (!userEntryKey || userEntryKey === lastRemindedUserEntryKey) {
					return false;
				}
				lastRemindedUserEntryKey = userEntryKey;
				return true;
			},
			message:
				"If you are starting a new task, or acting on a substantive new instruction, follow this mandatory skill activation sequence before substantive work: Step 1 - EVALUATE SKILLS: for each available skill, state [skill-name] - YES/NO - reason. Step 2 - LOAD SKILLS: for every YES skill, immediately read its SKILL.md before deep analysis; if no skills are relevant, state No skills needed and proceed. Step 3 - EVALUATE REFERENCES/SCRIPTS: for each loaded skill, identify references or scripts that are required now, deferred, or not needed, with a brief reason. If this is only a status update, inbox check, plan approval acknowledgement, or continuation of an already evaluated task, briefly state that no new skill evaluation is needed and continue.",
		},
		{
			on: "tool_execution_end",
			when: () => toolResultsSinceSkill >= threshold,
			message: () => {
				toolResultsSinceSkill = 0;
				return "You have used many tools since the last skill load. Before continuing, check whether a relevant skill should be loaded by reading its SKILL.md, or whether an already-loaded skill points to references/scripts you should read or run for the current analysis or teammate coordination. If none applies, ignore this reminder silently.";
			},
			cooldown: threshold,
		},
	];
}
