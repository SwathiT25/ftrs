/** The naming rules the server enforces (access/util.py, access/admin_service.py), so a form can say what is wrong while the person types. */

const LOGIN_EMAIL = /^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$/;
const LOGIN_NAME = /^[a-z0-9][a-z0-9._-]{2,63}$/;
const NAME = /^[A-Za-z0-9][A-Za-z0-9 ._-]{1,63}$/;
const ROLE_ID = /^[a-z][a-z0-9_]{2,40}$/;

export const LOGIN_RULE = "3–64 letters, digits, dots, dashes or underscores (or an e-mail address)";
export const NAME_RULE = "2–64 characters: letters, digits, spaces, dots, dashes or underscores";
export const ROLE_ID_RULE = "3–41 characters: lowercase letters, digits and _, starting with a letter";

export const isLogin = (v: string): boolean => { const t = v.trim().toLowerCase(); return LOGIN_EMAIL.test(t) || LOGIN_NAME.test(t); };

/** Null when fine (or still empty); otherwise what to fix. */
export const loginProblem = (v: string): string | null => (v.trim() === "" || isLogin(v) ? null : `Not a valid sign-in name. Use ${LOGIN_RULE}.`);
export const nameProblem = (v: string): string | null => (v.trim() === "" || NAME.test(v.trim()) ? null : `Not allowed. Use ${NAME_RULE}.`);
export const roleIdProblem = (v: string): string | null => (v === "" || ROLE_ID.test(v) ? null : `Not allowed. Use ${ROLE_ID_RULE}.`);
export const isName = (v: string): boolean => NAME.test(v.trim());
export const isRoleId = (v: string): boolean => ROLE_ID.test(v);
