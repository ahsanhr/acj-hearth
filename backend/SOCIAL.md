# Friends, discovery, and board invitations

The existing MongoDB account `_id` is the permanent identity used by friendships,
requests, and board membership. Names and email addresses may change. Display names
need not be unique; discovery results show the full ID to distinguish people with
matching names. Emails and authentication fields are never returned by discovery.

## Confirmed product behavior

- Every new board member must accept an invitation. Board creation and membership
  updates cannot add another person directly, even if a legacy opt-in record exists.
  Existing memberships remain valid; the creator joins their own board by creating it.
- Recipients choose Friends only / Anyone / Nobody in a dropdown. Friends only is
  the default. The current preference, friendship, and blocking state are checked
  both when sending and accepting a private board invitation.
- Name discovery starts enabled, with an immediate opt-out during signup. Account
  creation and the chosen discoverability value commit together. First-login
  onboarding explains discovery again and confirms discovery and invitation policy.
  Completing onboarding persists across sessions; choices remain editable in profile.
  Hiding name discovery still permits lookup by a shared full user ID.
- Search requires sign-in, supports literal case-insensitive partial names, and
  accepts a full user ID. Queries contain 2–128 characters and results page in
  batches of 20. Special regex characters are treated literally. Queries have a
  two-second database execution budget and per-account rate limits. Large user
  directories may eventually need a dedicated substring-search index/service;
  the original exact-name index alone does not accelerate every substring query.
- Friend requests require the recipient to accept. Crossing requests do not silently
  become friendships. Duplicate outgoing requests reuse the pending request.
  Recipients can decline, senders can cancel, and new friend requests can be disabled.
  Pending requests expire after 30 days; accepted friendships have no expiry.
- Only board owners can send private board invitations. Recipients see the board
  name and sender, but gain no board access until acceptance. Requests expire after
  seven days. Recipients can decline and owners can cancel. Duplicate pending
  invitations are not resent. Declines have a full 24-hour resend cooldown.
- Removing a friend cancels pending direct invitations between the pair and keeps
  existing board memberships. Blocking also removes friendship/pending requests,
  hides both accounts from each other's discovery, and prevents new friend requests
  or invitations in either direction, including joining the blocker's board through
  a shared link. Existing shared-board memberships are preserved. Unblocking does
  not restore old friendships or invitations. Either person may maintain their own
  block; one person's unblock does not override the other's block.
- Shared invitation links remain a separate owner control. Disabling links revokes
  existing links but does not disable private, recipient-specific invitations.
  Link acceptance is an explicit choice and cannot bypass a block.
- In-app unread counts refresh every ten seconds while the app is visible, and
  immediately on returning to the app or relevant activity. Requests appear without
  manually refreshing an open inbox. Polls never overlap, pause when hidden, back
  off on failures, and stop at logout. Stale responses cannot restore a prior session.
- The badge counts unread incoming pending friend requests and board invitations.
  A request is marked read when its inbox row is viewed; reading does not accept it.
  Read receipts contain both ID and creation time, so a stale receipt cannot mark
  a newer resend read. Counts exclude expired, cancelled, inactive, and missing
  senders/boards. Read receipts are scoped to the authenticated recipient.
- Background refresh preserves account drafts, inbox pagination, and unchanged
  focused controls. Credential edits coordinate with refresh-cookie operations so
  an obsolete background 401 cannot overwrite a successful email/password change.

## Follow-up scope

Individual blocking is included. Reporting/moderation and email/push delivery will
be addressed separately, as requested. Typo-tolerant fuzzy search, a permanent
activity/audit feed, and streaming notifications are also outside this change.
Automatic updates use polling rather than an additional delivery service.
Rate limits are process-local, as with the existing authentication limits; a
multi-worker deployment needs a coordinated limit store. Inbox records are
operational state, not a permanent invitation audit log.

## Persistence and consistency

Migration v2 creates discovery, unique friendship-pair and board/recipient, inbox
paging, and expiry indexes. Migration v3 adds unique directional block records and
block/unread lookup indexes. Existing account and board records need no backfill.
The existing deployment migration step runs these versions before app startup.

Beanie models cover `social_preferences`, `friendships`, `direct_board_invitations`,
and `user_blocks`. Ordinary reads and inserts use the scoped ODM helpers. Atomic
transitions use the existing PyMongo transaction session. Relationship writes lock
participant accounts in ID order before boards, coordinating with privacy changes,
blocking, friendship removal, and account disable/deletion. Read receipts do not take
the account mutation lock; conditional writes only affect the matching
recipient/request version. Transient write conflicts retain the existing retryable
`database_busy` response. Accepted friendships remove their TTL field; logical
expiry is enforced without waiting for MongoDB's TTL cleanup. Deletion cleans up
social preferences, friendships, blocks, and invitations in the existing account
transaction, including invitations attached to owned boards.

## API

All paths start with `/api/v1` and require a bearer session except registration.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/users` | Register with optional strict boolean `discoverable` |
| GET | `/users/search?q=...&cursor=...` | Partial-name or full-ID discovery |
| GET / PATCH | `/users/me/social-preferences` | Discovery, requests, invite policy, onboarding completion |
| GET | `/friends?view=friends\|incoming\|outgoing&cursor=...` | Friends and request inboxes |
| POST | `/friends/requests` | Send `{ "user_id": "..." }` |
| POST | `/friends/requests/{id}/accept\|decline\|cancel` | Resolve a friend request |
| DELETE | `/friends/{user_id}` | Remove friendship while preserving boards |
| POST | `/boards/{board_id}/direct-invitations` | Owner sends `{ "user_id": "..." }` |
| GET | `/board-invitations?direction=incoming\|outgoing&cursor=...` | Private invitation inboxes |
| POST | `/board-invitations/{id}/accept\|decline\|cancel` | Resolve a board invitation |
| GET | `/users/me/blocked?cursor=...` | Own block list, paginated |
| POST / DELETE | `/users/{id}/block` | Block or unblock a person |
| GET | `/social/notifications` | Unread pending friend/invitation counts |
| POST | `/social/notifications/read` | Version-scoped receipt batches (at most 100 per type) |

A receipt body contains `friend_requests` and/or `board_invitations`, each an array
of `{ "id": "...", "createdAt": "...timezone-aware timestamp..." }` from the inbox.
Reads never grant friendship or board membership. The retired direct-add preference
endpoint and checkbox are removed.

Search allows 60 attempts per authenticated account per default 60-second window;
friend and board invitation sends each allow 10. Transition/block endpoints allow
30 per family. Exhaustion returns 429 and Retry-After. Existing authentication and
registration limits remain in place. Private social responses use Cache-Control:
no-store.
