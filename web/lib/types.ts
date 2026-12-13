// Shapes of the Python dashboard's JSON API (src/takeout/dashboard.py).

export type Level = "ok" | "warn" | "bad" | "you";

export type Status = {
  level: Level;
  kind: "working" | "stalled" | "waiting" | "error" | "stopped" | "never" | "placing" | "quarantining" | "placed";
  done?: number;
  total?: number;
  quarantined?: number;
  stage?: string;
  minutes?: number;
  pending?: number;
  error?: string | null;
  since?: number | null;
  progressChanged?: number | null;
  heartbeat?: number | null;
  started?: number | null;
  previousError?: { error: string; time: number | null };
};

export type StageState = "done" | "active" | "todo";

export type Stage = {
  id: "extract" | "probe" | "phash" | "dedupe" | "metadata" | "place";
  label: string;
  done: number;
  total: number;
  state: StageState;
  unit: "bytes" | "files" | "images" | null;
  note?: string;
  files?: number;
  filesTotal?: number;
  rate?: number;
  eta?: number | null;
  quarantined?: number;
  quarantineTotal?: number;
};

export type GroupType = "exact" | "same_pixels" | "same_name" | "timelapse_copy" | "snapchat" | "original_name" | "same_exposure" | "live_motion" | "lookalike";

export type Progress = {
  status: Status;
  stages: Stage[];
  dupes: {
    newFromGoogle: number;
    alreadyOnNas: number;
    nasToQuarantine: number;
    lookalikePending: number;
    groups: Record<GroupType, number>;
  } | null;
  disks: { name: string; busy: number }[];
  freeBytes: number;
  totalBytes: number;
  log: string[];
  now: number;
};

export type Member = {
  key: string; // "item:123" (Takeout) or "nas:45" (already in the photo share)
  name: string;
  origin: "takeout" | "nas";
  size: number;
  w: number | null;
  h: number | null;
  date: string | null;
  live: boolean;
  video: boolean;
  alwaysKept?: string | null;
  goesInto?: string | null; // one of your NAS folders: this better copy replaces the one of yours set aside there // a NAS folder whose files are never set aside (e.g. "SynologyDrive/Loop")
  why: string | null;
  keeper: boolean;
  suggested: boolean;
};

export type Group = {
  id: number;
  key: string; // the sorted member list: names the group across dedupe re-runs
  type: GroupType;
  status: "pending" | "decided" | "auto";
  members: Member[];
};

export type Counts = { pending: number; decided: number };

export type ReviewResponse = {
  ready: boolean;
  show: "pending" | "decided";
  groups: Group[];
  counts: Counts;
  hasMore: boolean;
};

export type DecideOp = "keep" | "all" | "none" | "undo" | "page";

export type DecideResponse = {
  results: { key: string; ok: boolean; error: string | null; group: Group | null }[];
  counts: Counts;
};

export type AutoResponse = {
  ready: boolean;
  type: GroupType;
  groups: Group[];
  counts: Partial<Record<GroupType, number>>;
  page: number;
  hasMore: boolean;
};

// ----- /api/people: Google names -> Immich face groups -----
export type FaceGroup = {
  id: string; // Immich person id
  share: number; // fraction of this group's named photos that carry the proposed name
  strong: number; // single-face, single-name photos that agree
  faces: number;
  photos: number; // photos of this group that have any Google names
  confident: boolean;
  runnerUp: { name: string; share: number } | null;
};

export type PersonResult = {
  name: string;
  target: string;
  merged: string[];
  renamed_from: string | null;
  error: string | null;
  at?: number;
};

export type PersonProposal = {
  name: string;
  faces: number;
  allConfident: boolean;
  groups: FaceGroup[];
  apply: boolean;
  include: string[];
  result: PersonResult | null;
};

export type PeopleResponse =
  | { ready: false }
  | {
      ready: true;
      running: boolean;
      people: PersonProposal[];
      summary: {
        googleNames: number;
        matched: number;
        groups: number;
        confident: number;
        unmatched: string[];
        photosWithNames: number;
      };
    };

export type PeopleChoice = { name: string; apply: boolean; include: string[] };
