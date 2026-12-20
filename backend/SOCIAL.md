# Friends, discovery, and board invitations

An account's existing MongoDB `_id` is its permanent identity. Names and email
addresses can change without changing friendships, requests, or board membership.
Names need not be unique. Search results show the full ID to distinguish people
with the same name; no email addresses or account authentication fields are returned.

## Initial behavior and assumptions

- Search requires sign-in and an exact display name, ignoring case, or a full user
  ID. Results, friend lists, and inboxes page in batches of 20. Name discovery is
  initially enabled and can be disabled. A shared full ID still permits lookup.
- Friend requests require the recipient to accept. Either direction may send the
  first request; a crossing request does not silently accept the incoming one.
  Duplicate outgoing requests return the existing pending request. Recipients can
  decline and senders can cancel. Friendship is mutual after acceptance.
- New friend requests can be disabled in social preferences. Pending friend
  requests expire after 30 days; accepted friendships have no expiry. Declining
  puts the pair on a 24-hour resend cooldown. Removing a friend cancels pending
  direct board invitations between the two people and keeps existing memberships.
- Only board owners can send direct board invitations. Recipients initially accept
  requests only from current friends, and may choose Anyone or Nobody instead.
  Invites expire after seven days and do not grant access until accepted. The
  recipient's current policy and friendship are checked again when accepting.
  Recipients can decline, owners can cancel, and declined invitations have a
  24-hour resend cooldown. Duplicate pending invitations are not resent.
- Disabling shared invitation links revokes those links. It does not disable
  private, recipient-specific invitations. Accepting a shared link remains an
  explicit choice regardless of the direct-invitation preference.
- Direct additions through the older board membership API are now **off by
  default**, including for accounts with no preference record. They are allowed
  only after the recipient explicitly enables the separate direct-add setting.
  This exception is distinct from invitations. It can be removed if the product
  decision is to require acceptance for every new membership.
- Requests are shown in the profile, refreshed when opening it or pressing
  Refresh friends and invitations. There is no background notification delivery.

## Remaining product decisions and gaps

The initial defaults above are provisional: friends-only versus broader direct
invitations; discoverable by default versus explicit opt-in; and retaining the
explicit direct-add exception versus requiring acceptance for every membership.
The settings make the defaults reviewable in the current draft PR.

Partial-name/fuzzy search, individual user blocking/reporting, email notifications,
push notifications, and live cross-tab inbox updates are not included. New friend
requests can be disabled globally, declining applies a cooldown, and authenticated
search/request endpoints have bounded per-process rate limits. A larger deployment
will need coordinated rate limiting across workers, as with the existing auth
limits. Inbox records are operational state, not a permanent invitation audit log.

## Persistence and consistency

Migration v2 creates a case-insensitive name lookup index, unique friendship-pair
and board/recipient indexes, inbox paging indexes, and expiry indexes. Existing
account and board records need no backfill. It must run before starting the new
application, using the existing deployment migration step.

Beanie models cover `social_preferences`, `friendships`, and
`direct_board_invitations`; ordinary inserts and reads use the scoped ODM helpers.
Preferences are separate from older account schemas for rollback compatibility.
Atomic transitions use the existing PyMongo transaction session. Writes touch
participant accounts in ID order before boards, coordinating with privacy changes,
friend removal, account disable/deletion, and concurrent invitations. Transient
write conflicts may return the existing `database_busy` response; clients can retry.
Accepted friendship records remove their expiry so MongoDB cannot prune friends.
Expired or revoked records are rejected immediately without waiting for TTL cleanup.
Account deletion removes social preferences, friendship records, and invitations
involving that account or its owned boards within the existing deletion transaction.

## API

All paths start with `/api/v1` and require a bearer session.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/users/search?q=...&cursor=...` | Exact name or full-ID discovery |
| GET / PATCH | `/users/me/social-preferences` | Discovery, friend requests, board invite policy |
| GET | `/friends?view=friends\|incoming\|outgoing&cursor=...` | Friends and request inboxes |
| POST | `/friends/requests` | Send `{ "user_id": "..." }` |
| POST | `/friends/requests/{id}/accept\|decline\|cancel` | Resolve a friend request |
| DELETE | `/friends/{user_id}` | Remove friendship without leaving boards |
| POST | `/boards/{board_id}/direct-invitations` | Owner sends `{ "user_id": "..." }` |
| GET | `/board-invitations?direction=incoming\|outgoing&cursor=...` | Private invitation inboxes |
| POST | `/board-invitations/{id}/accept\|decline\|cancel` | Resolve a board invitation |

Search allows 60 attempts per authenticated account per default 60-second window;
friend-request sends and board-invitation sends each allow 10. Transition endpoints
allow 30 per action family. Exhaustion returns 429 with Retry-After. Existing limits
on authentication and registration remain in place.
