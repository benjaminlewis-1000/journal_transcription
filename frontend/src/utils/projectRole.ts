import type { Project, ProjectRole } from "../api/client";

/** The role a project's screens go by. An api that doesn't report one
 * (`my_role` missing, i.e. older than it) gets everything shown, as
 * before: the api still refuses whatever the role doesn't allow. */
export function roleOf(project: Pick<Project, "my_role"> | null | undefined): ProjectRole | null {
  if (!project) return null;
  return project.my_role === undefined ? "owner" : project.my_role;
}

/** Editors and owners change pages (review, split review, picture boxes,
 * reading-screen edits, re-stitching); viewers only read. */
export const canEdit = (role: ProjectRole | null) => role === "owner" || role === "editor";

/** Owner-only: ingest, submitting pages for transcription, notebook layout. */
export const isOwner = (role: ProjectRole | null) => role === "owner";
