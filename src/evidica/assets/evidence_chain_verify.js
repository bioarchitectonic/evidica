// Checks an Evidence Chain record in a browser or in Node, with no network and
// no library. This one file is copied into evidence-chain.html and is run by
// the tests on the test vectors, so the tested code is the code that ships.
"use strict";

// SHA-256 of the UTF-8 bytes of a string, as lowercase hex.
function sha256Hex(text) {
  var K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
  var h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  var bytes = new TextEncoder().encode(text);
  var length = bytes.length;
  var padded = new Uint8Array(((length + 8) >> 6 << 6) + 64);
  padded.set(bytes);
  padded[length] = 0x80;
  var view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(length / 0x20000000));
  view.setUint32(padded.length - 4, (length << 3) >>> 0);
  var w = new Uint32Array(64);
  for (var offset = 0; offset < padded.length; offset += 64) {
    for (var i = 0; i < 16; i++) w[i] = view.getUint32(offset + 4 * i);
    for (i = 16; i < 64; i++) {
      var x = w[i - 15], y = w[i - 2];
      var s0 = (x >>> 7 | x << 25) ^ (x >>> 18 | x << 14) ^ (x >>> 3);
      var s1 = (y >>> 17 | y << 15) ^ (y >>> 19 | y << 13) ^ (y >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
    for (i = 0; i < 64; i++) {
      var t1 = (k + ((e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7)) +
                ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      var t2 = (((a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10)) +
                ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      k = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0; h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
    h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0; h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + k) >>> 0;
  }
  return h.map(function (word) { return ("0000000" + word.toString(16)).slice(-8); }).join("");
}

// The chain rule: event_hash = SHA-256(previous_event_hash + event_json). The
// text of event_json is hashed as it is stored and is never serialised again
// here, because JavaScript and Python write some numbers differently.
function chainErrors(events) {
  var previous = "", errors = [];
  events.forEach(function (event, index) {
    var expected = sha256Hex(previous + event.event_json);
    if (event.previous_event_hash !== previous) errors.push({index: index, error: "previous_hash_mismatch"});
    if (event.event_hash !== expected) errors.push({index: index, error: "event_hash_mismatch"});
    previous = event.event_hash;
  });
  return {errors: errors, head: previous};
}

function sameValue(a, b) {
  if (a === b) return true;
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  var keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every(function (key) {
    return Object.prototype.hasOwnProperty.call(b, key) && sameValue(a[key], b[key]);
  });
}

// What an evidence_added event holds of the passage it froze, from 1.2.6.
var PASSAGE = ["quote_sha256", "page", "document_sha256"];

// What the hashed events say about each claim: the hash of its text, whether
// it is archived, the evidence it holds with each role and, from 1.2.6, each
// frozen passage, and the review that still stands. Every decision on a claim
// but a new label ends its review.
function chainState(hashed) {
  var groups = {};
  hashed.forEach(function (event) {
    if (!event || typeof event !== "object" || !event.payload || typeof event.payload !== "object" ||
        event.group_id === null || event.group_id === undefined) return;
    var kind = event.event_type, payload = event.payload;
    var group = groups[event.group_id] || (groups[event.group_id] =
      {claimHash: null, archived: false, evidence: {}, passages: {}, review: null});
    if (kind === "group_updated" && !("archived" in payload)) return;
    group.review = null;
    if (kind === "group_created" || kind === "group_reanchored") group.claimHash = payload.claim_hash;
    else if (kind === "group_updated") group.archived = Boolean(payload.archived);
    else if ((kind === "evidence_added" || kind === "evidence_updated") && "evidence_role" in payload) {
      group.evidence[payload.link_id] = payload.evidence_role;
      if (kind === "evidence_added") {
        var passage = group.passages[payload.link_id] = {};
        PASSAGE.forEach(function (key) { if (key in payload) passage[key] = payload[key]; });
      }
    } else if (kind === "evidence_removed") delete group.evidence[payload.link_id];
    else if (kind === "group_reviewed") group.review = payload.review_basis_hash;
  });
  return groups;
}

// The checks of `evidica verify` that a page can make on its own copy of the
// record: the chain, the audit block, and the claims, the evidence and the
// reviews against what the chain holds. Two checks stay with `evidica verify`:
// the files against manifest.sha256, and the review basis recomputed from the
// content.
function verifyRecord(data) {
  var events = data.events || [];
  var chain = chainErrors(events);
  var hashed = events.map(function (event, index) {
    var parsed = null;
    try { parsed = JSON.parse(event.event_json); } catch (error) { parsed = null; }
    var shown = parsed !== null && typeof parsed === "object" && sameValue(parsed, event.event) &&
      Object.keys(parsed).every(function (key) { return key === "payload" || sameValue(parsed[key], event[key]); });
    if (!shown) chain.errors.push({index: index, error: "event_fields_mismatch"});
    return parsed;
  });
  chain.errors.sort(function (a, b) { return a.index - b.index; });
  var state = chainState(hashed);

  var audit = [];
  if (data.audit.event_count !== events.length) {
    audit.push("the audit block counts " + data.audit.event_count + " events, the chain has " + events.length);
  }
  if (data.audit.head_hash !== chain.head) audit.push("the audit block's head hash is not the chain's");

  var shownGroups = {};
  data.groups.forEach(function (group) { shownGroups[group.id] = true; });
  var claims = Object.keys(state).filter(function (id) { return !shownGroups[id]; })
    .map(function (id) { return id + ": the chain holds this claim and the export does not"; });
  if (Object.keys(shownGroups).length !== data.groups.length) claims.push("a claim is listed twice");
  var evidence = [], evidenceCount = 0, frozenCount = 0, reviews = [];
  var reviewed = data.groups.filter(function (group) {
    return group.status === "reviewed" || group.effective_status === "reviewed";
  });
  data.groups.forEach(function (group) {
    var held = state[group.id];
    if (sha256Hex(group.claim.claim_text) !== group.claim.claim_hash) {
      claims.push(group.id + ": the claim text does not match its hash");
    } else if (!held || held.claimHash !== group.claim.claim_hash) {
      claims.push(group.id + ": the claim is not the one the chain records");
    } else if ((group.archived_at !== null && group.archived_at !== undefined) !== held.archived) {
      claims.push(group.id + ": archived in the export and not in the chain, or the other way round");
    }
    var shown = {};
    group.evidence.forEach(function (item) { shown[item.id] = item.evidence_role; });
    evidenceCount += group.evidence.length;
    // An id listed twice would hide one of the two items behind the other.
    if (Object.keys(shown).length !== group.evidence.length || !sameValue(shown, held ? held.evidence : {})) {
      evidence.push(group.id + ": the evidence items or their roles are not the ones the chain holds");
      return;
    }
    group.evidence.forEach(function (item) {
      var passage = held.passages[item.id];
      if (!passage || Object.keys(passage).length === 0) return;   // attached before 1.2.6
      frozenCount += 1;
      // Hashed as text only: a quote that is no text matches nothing.
      var shownPassage = {quote_sha256: typeof item.quote === "string" ? sha256Hex(item.quote) : null,
                          page: item.page, document_sha256: item.document_sha256};
      if (!Object.keys(passage).every(function (key) { return sameValue(shownPassage[key], passage[key]); })) {
        evidence.push(group.id + ": the quote, the page or the file hash of " + item.id +
                      " is not the one the chain holds");
      }
    });
  });
  reviewed.forEach(function (group) {
    var held = state[group.id];
    if (!held || !held.review || held.review !== group.review_basis_hash) {
      reviews.push(group.id + ": the chain holds no standing review for this claim");
    }
  });
  // "complete" is the export's word for: every claim that is not archived is
  // reviewed, and there is one.
  var active = data.groups.filter(function (group) {
    return group.archived_at === null || group.archived_at === undefined;
  });
  if (data.verification_status === "complete" && !(active.length && active.every(function (group) {
    return group.effective_status === "reviewed";
  }))) reviews.push("the export calls itself complete, and not every claim is reviewed");

  var checks = [
    {check: "chain", summary: events.length + " events, each hash recomputed from event_json",
     problems: chain.errors.map(function (e) { return "event " + e.index + " (" + events[e.index].id + "): " + e.error; })},
    {check: "audit", summary: "the head hash and the event count against the audit block", problems: audit},
    {check: "claims", summary: data.groups.length + " claims against their hashes and the chain", problems: claims},
    {check: "evidence", summary: evidenceCount + " evidence items and their roles against the chain, and the quote, page and file hash of " + frozenCount + " of them", problems: evidence},
    {check: "reviews", summary: reviewed.length + " reviewed claims against the review that stands in the chain", problems: reviews}];
  checks.forEach(function (check) { check.ok = check.problems.length === 0; });
  return {verified: checks.every(function (check) { return check.ok; }), head: chain.head, checks: checks};
}

if (typeof module !== "undefined") module.exports = {sha256Hex: sha256Hex, chainErrors: chainErrors, verifyRecord: verifyRecord};
