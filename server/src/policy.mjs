// Persistence policies for the local-only testbed server.
//
// Every commit path routes through one commit(entity, fn, policy). The policy is
// switched at runtime. Do NOT harden outside the selected policy — hardening IS
// the policy. Three modes:
//
//   NAIVE   read-modify-write, no locking, commit after handler returns. Most
//           permissive. Two concurrent commits can read the same base and one
//           write can clobber the other (lost update). No idempotency.
//   ORDERED per-entity serialised queue, last-write-wins. Commits to the same
//           entity run one-at-a-time in arrival order; different entities
//           proceed concurrently. No idempotency.
//   MUTEX   per-entity lock held across the WHOLE commit (read -> fn -> write),
//           plus idempotency key on message id. No interleave, no double-apply.

export const POLICIES = ['NAIVE', 'ORDERED', 'MUTEX'];

let _current = process.env.POLICY || 'NAIVE';
if (!POLICIES.includes(_current)) _current = 'NAIVE';

export function currentPolicy() { return _current; }
export function setPolicy(p) {
  if (!POLICIES.includes(p)) throw new Error('unknown policy ' + p);
  _current = p;
  return _current;
}
