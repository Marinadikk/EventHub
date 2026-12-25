# Database schema

PostgreSQL 16, all primary keys are `UUID` (generated client-side via
`uuid4`). Timestamps are `timestamptz`; `created_at`/`updated_at` use
`server_default now()` and `onupdate now()`.

## ER diagram

```mermaid
erDiagram
    users ||--o{ events : organizes
    users ||--o{ bookings : makes
    categories ||--o{ events : categorizes
    events ||--o{ bookings : has
    bookings ||--o{ booking_status_history : records

    users {
        uuid id PK
        varchar email UK
        varchar password_hash
        varchar full_name
        user_role role
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }

    categories {
        uuid id PK
        varchar name UK
        varchar slug UK
        varchar description
        timestamptz created_at
    }

    events {
        uuid id PK
        varchar title
        text description
        varchar venue
        varchar city
        timestamptz starts_at
        timestamptz ends_at
        int ticket_capacity
        int available_tickets
        event_status status
        uuid organizer_id FK
        uuid category_id FK
        timestamptz created_at
        timestamptz updated_at
    }

    bookings {
        uuid id PK
        uuid user_id FK
        uuid event_id FK
        int quantity
        booking_status status
        timestamptz expires_at
        timestamptz confirmed_at
        timestamptz created_at
        timestamptz updated_at
    }

    booking_status_history {
        uuid id PK
        uuid booking_id FK
        booking_status old_status
        booking_status new_status
        timestamptz changed_at
    }
```

## Tables

### `users`

| Column          | Type          | Constraints                          |
|-----------------|---------------|--------------------------------------|
| id              | UUID          | PK                                   |
| email           | VARCHAR(320)  | NOT NULL, UNIQUE, indexed            |
| password_hash   | VARCHAR(255)  | NOT NULL (Argon2 hash, never plain)  |
| full_name       | VARCHAR(255)  | NOT NULL                             |
| role            | user_role     | NOT NULL, default `user`             |
| is_active       | BOOLEAN       | NOT NULL, default `true`             |
| created_at      | TIMESTAMPTZ   | NOT NULL, default now()              |
| updated_at      | TIMESTAMPTZ   | NOT NULL, default now(), onupdate    |

`user_role` enum: `user`, `organizer`, `admin`.

### `categories`

| Column       | Type         | Constraints                |
|--------------|--------------|----------------------------|
| id           | UUID         | PK                         |
| name         | VARCHAR(120) | NOT NULL, UNIQUE           |
| slug         | VARCHAR(140) | NOT NULL, UNIQUE           |
| description  | VARCHAR(1000)| nullable                   |
| created_at   | TIMESTAMPTZ  | NOT NULL, default now()    |

### `events`

| Column             | Type         | Constraints                                                        |
|--------------------|--------------|--------------------------------------------------------------------|
| id                 | UUID         | PK                                                                 |
| title              | VARCHAR(255) | NOT NULL                                                           |
| description        | TEXT         | NOT NULL                                                           |
| venue              | VARCHAR(255) | NOT NULL                                                           |
| city               | VARCHAR(120) | NOT NULL                                                           |
| starts_at          | TIMESTAMPTZ  | NOT NULL                                                           |
| ends_at            | TIMESTAMPTZ  | NOT NULL                                                           |
| ticket_capacity    | INTEGER      | NOT NULL, CHECK > 0                                                |
| available_tickets  | INTEGER      | NOT NULL, CHECK >= 0, CHECK <= ticket_capacity                    |
| status             | event_status | NOT NULL, default `draft`                                          |
| organizer_id       | UUID         | NOT NULL, FK → users.id ON DELETE RESTRICT, indexed               |
| category_id        | UUID         | nullable, FK → categories.id ON DELETE SET NULL, indexed          |
| created_at         | TIMESTAMPTZ  | NOT NULL, default now()                                            |
| updated_at         | TIMESTAMPTZ  | NOT NULL, default now(), onupdate                                  |

`event_status` enum: `draft`, `published`, `cancelled`.

### `bookings`

| Column       | Type         | Constraints                                                        |
|--------------|--------------|--------------------------------------------------------------------|
| id           | UUID         | PK                                                                 |
| user_id      | UUID         | NOT NULL, FK → users.id ON DELETE RESTRICT, indexed               |
| event_id     | UUID         | NOT NULL, FK → events.id ON DELETE RESTRICT                        |
| quantity     | INTEGER      | NOT NULL, CHECK > 0                                                |
| status       | booking_status | NOT NULL, default `pending`                                      |
| expires_at   | TIMESTAMPTZ  | NOT NULL                                                           |
| confirmed_at | TIMESTAMPTZ  | nullable                                                           |
| created_at   | TIMESTAMPTZ  | NOT NULL, default now()                                            |
| updated_at   | TIMESTAMPTZ  | NOT NULL, default now(), onupdate                                  |

Indexes:

- `ix_bookings_status_expires_at` on `(status, expires_at)` — serves the expiration sweep.
- `ix_bookings_event_id`, `ix_bookings_user_id` — owner and organizer lookups.

`booking_status` enum: `pending`, `confirmed`, `cancelled`, `expired`.

### `booking_status_history`

| Column       | Type           | Constraints                                   |
|--------------|----------------|-----------------------------------------------|
| id           | UUID           | PK                                            |
| booking_id   | UUID           | NOT NULL, FK → bookings.id ON DELETE CASCADE, indexed |
| old_status   | booking_status | nullable (NULL = initial creation record)     |
| new_status   | booking_status | NOT NULL                                      |
| changed_at   | TIMESTAMPTZ    | NOT NULL, default now()                       |

Every status change — user-initiated or worker-initiated — appends one row,
providing a complete audit trail.

## Ticket count consistency

`events.available_tickets` is the single source of truth for sellable
tickets:

```
available_tickets = ticket_capacity - SUM(quantity of bookings
                     WHERE status IN ('pending', 'confirmed'))
```

The counter is maintained **incrementally inside the same transaction** as
the booking operation:

- **Create booking (PENDING):** `available_tickets -= quantity` atomically
  with the INSERT, guarded by `WHERE available_tickets >= quantity`.
- **Confirm:** no counter change — tickets stay deducted.
- **Cancel / Expire:** `available_tickets += quantity` once, guarded by the
  status predicate so it can happen exactly once.

Because the counter lives on the `events` row and is only mutated under a
row lock (`SELECT ... FOR UPDATE`), PostgreSQL serializes all concurrent
reservations for the same event and overselling is impossible. The CHECK
constraints (`>= 0`, `<= capacity`) act as a last line of defense: even a
buggy write cannot produce an inconsistent counter.

## Deletion policy

`users` and `events` use `ON DELETE RESTRICT` for bookings — financial/audit
data is never silently destroyed. `booking_status_history` cascades with
its booking (it has no meaning without it). `categories` use `SET NULL` so
deleting a category never deletes events.
