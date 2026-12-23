-- TableJudge's tables, applied by scripts/setup_db.py on every start. Safe to re-run: everything
-- is "if not exists". Add new tables, columns and indexes the same way; rename or remove things
-- with a one-off statement (see README).
--
-- Every table has audit columns, and row-level security with no policies, so Supabase's public
-- REST API (anon key) can't read it. The app connects as the postgres role, which bypasses RLS.
-- LangGraph creates its own tables for variants and the agent's memory (setup_db.py).

-- pgvector. On Supabase, extensions live in the "extensions" schema.
create schema if not exists extensions;
create extension if not exists vector with schema extensions;

-- Keep updated_at / "updatedAt" current on every update.
create or replace function public.set_updated_at() returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end;
$$;
create or replace function public.set_updated_at_camel() returns trigger language plpgsql as $$
begin
  new."updatedAt" := now();
  return new;
end;
$$;

-- Accounts: Chainlit's users table plus ours. A publisher is a user with company_name set.
-- Chainlit fixes the quoted table and column names; its queries only name the columns it uses.
create table if not exists public."User" (
  account_id    bigint generated always as identity primary key,  -- what our tables reference
  identifier    text not null unique,                             -- the username
  name          text not null,
  password_hash text not null,
  company_name  text,
  "createdAt"   timestamptz not null default now(),
  "updatedAt"   timestamptz not null default now(),
  created_by    bigint references public."User" (account_id),
  updated_by    bigint references public."User" (account_id),
  id            text not null unique default gen_random_uuid()::text,  -- Chainlit's user id
  metadata      jsonb not null default '{}'                            -- sent to the browser: no secrets
);
-- Usernames are unique regardless of case.
create unique index if not exists users_username_lower_key on public."User" (lower(identifier));

-- games: one per publisher and name. Company details come from the publisher's account.
create table if not exists public.games (
  id            bigint generated always as identity primary key,
  name          text   not null,
  publisher_id  bigint not null references public."User" (account_id),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  created_by    bigint references public."User" (account_id),
  updated_by    bigint references public."User" (account_id)
);
create unique index if not exists games_publisher_name_key on public.games (publisher_id, lower(name));

-- rulebooks: one per uploaded PDF. The PDF and its generated Markdown are stored side by side
-- in the storage bucket; the object ids come from Supabase Storage's upload response.
create table if not exists public.rulebooks (
  id                  bigint generated always as identity primary key,
  game_id             bigint not null references public.games (id),
  original_filename   text   not null,
  size_bytes          bigint not null,
  storage_bucket      text   not null,
  pdf_path            text,
  pdf_object_id       uuid,
  markdown_path       text,
  markdown_object_id  uuid,
  status              text   not null default 'uploading'
                      check (status in ('uploading', 'rendering', 'converting', 'chunking', 'embedding', 'ready', 'failed')),
  error_message       text,
  conversion_model    text,
  chunk_count         integer,
  page_count          integer check (page_count is null or page_count >= 0),
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now(),
  created_by          bigint references public."User" (account_id),
  updated_by          bigint references public."User" (account_id)
);
create index if not exists rulebooks_game_id_idx on public.rulebooks (game_id);

-- rulebook_chunks: section-aware chunks of a rulebook's Markdown, with the PDF pages they cover.
create table if not exists public.rulebook_chunks (
  id            uuid    primary key default gen_random_uuid(),
  rulebook_id   bigint  not null references public.rulebooks (id) on delete cascade,
  game_id       bigint  not null references public.games (id),
  game_name     text    not null,
  chunk_index   integer not null,
  section_path  text[]  not null default '{}',
  heading       text,
  content       text    not null,
  page_start    integer,
  page_end      integer,
  char_count    integer not null,
  metadata      jsonb   not null default '{}',
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  created_by    bigint references public."User" (account_id),
  updated_by    bigint references public."User" (account_id),
  unique (rulebook_id, chunk_index)
);
create index if not exists rulebook_chunks_game_id_idx on public.rulebook_chunks (game_id);
-- Keyword half of hybrid search (search.py): words of each chunk, stemmed, with its heading.
alter table public.rulebook_chunks add column if not exists search_text tsvector
  generated always as (to_tsvector('english', coalesce(heading, '') || ' ' || content)) stored;
create index if not exists rulebook_chunks_search_text_idx on public.rulebook_chunks using gin (search_text);

-- chunk_embeddings: one vector per chunk and embedding model. The size is fixed at 1536
-- (text-embedding-3-small); a model with a different size needs this column changed.
create table if not exists public.chunk_embeddings (
  id               bigint generated always as identity primary key,
  chunk_id         uuid    not null references public.rulebook_chunks (id) on delete cascade,
  embedding_model  text    not null,
  dimensions       integer not null,
  embedding        extensions.vector(1536) not null,
  metadata         jsonb   not null default '{}',
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  created_by       bigint references public."User" (account_id),
  updated_by       bigint references public."User" (account_id),
  unique (chunk_id, embedding_model)
);
create index if not exists chunk_embeddings_embedding_hnsw_idx
  on public.chunk_embeddings using hnsw (embedding extensions.vector_cosine_ops);

-- rulebook_pages: one image per PDF page (page_number = physical PDF page, first = 1), stored in
-- the bucket next to the PDF, so answers can show the cited pages.
create table if not exists public.rulebook_pages (
  id                 bigint  generated always as identity primary key,
  rulebook_id        bigint  not null references public.rulebooks (id) on delete cascade,
  page_number        integer not null check (page_number >= 1),
  storage_bucket     text    not null,
  storage_path       text    not null,
  storage_object_id  uuid,
  mime_type          text    not null,
  width              integer not null,
  height             integer not null,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  created_by         bigint references public."User" (account_id),
  updated_by         bigint references public."User" (account_id),
  unique (rulebook_id, page_number)
);

-- clarifications: questions players sent to a game's publisher when the rulebook didn't settle
-- a rule. The publisher answers in a chat (publisher_thread); the answers are saved as facts in
-- the LangGraph store under ("games", "<game_id>", "facts").
create table if not exists public.clarifications (
  id                bigint generated always as identity primary key,
  game_id           bigint not null references public.games (id) on delete cascade,
  question          text   not null,
  asked_by          bigint references public."User" (account_id) on delete set null,  -- null: a guest
  asked_in_thread   text   not null,
  status            text   not null default 'open' check (status in ('open', 'answered')),
  publisher_thread  text   unique,
  answered_by       bigint references public."User" (account_id) on delete set null,
  answered_at       timestamptz,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  created_by        bigint references public."User" (account_id) on delete set null,
  updated_by        bigint references public."User" (account_id) on delete set null
);
create index if not exists clarifications_game_status_idx on public.clarifications (game_id, status);

-- Chat history, in Chainlit's own tables (its ChainlitDataLayer). A chat's owner is who created it.
create table if not exists public."Thread" (
  id          text primary key,
  name        text,
  "userId"    text references public."User" (id) on delete cascade,
  metadata    jsonb not null default '{}',
  tags        text[] not null default '{}',
  "createdAt" timestamptz not null default now(),
  "updatedAt" timestamptz not null default now(),
  "deletedAt" timestamptz
);
create index if not exists "Thread_userId_updatedAt_idx" on public."Thread" ("userId", "updatedAt" desc);

-- Messages and tool calls. Start and end are UTC without a time zone, as Chainlit sends them.
create table if not exists public."Step" (
  id          text primary key,
  "threadId"  text references public."Thread" (id) on delete cascade,
  "parentId"  text references public."Step" (id) on delete cascade,
  name        text,
  type        text not null,
  input       text,
  output      text,
  metadata    jsonb not null default '{}',
  "showInput" text,
  "isError"   boolean default false,
  "startTime" timestamp,
  "endTime"   timestamp,
  "createdAt" timestamptz not null default now(),
  "updatedAt" timestamptz not null default now()
);
create index if not exists "Step_threadId_startTime_idx" on public."Step" ("threadId", "startTime");
create index if not exists "Step_parentId_idx" on public."Step" ("parentId");

-- What is attached to a message: here, the rulebook page images (their address, not a copy).
create table if not exists public."Element" (
  id             text primary key,
  "threadId"     text references public."Thread" (id) on delete cascade,
  "stepId"       text references public."Step" (id) on delete cascade,
  metadata       jsonb not null default '{}',
  mime           text,
  name           text,
  "objectKey"    text,
  url            text,
  "chainlitKey"  text,
  display        text,
  size           text,
  language       text,
  page           integer,
  props          jsonb not null default '{}',
  "autoPlay"     boolean,
  "playerConfig" jsonb,
  "createdAt"    timestamptz not null default now(),
  "updatedAt"    timestamptz not null default now()
);
create index if not exists "Element_threadId_idx" on public."Element" ("threadId");
create index if not exists "Element_stepId_idx" on public."Element" ("stepId");

-- Thumbs up/down. The buttons are hidden, but Chainlit reads this table with every chat.
create table if not exists public."Feedback" (
  id          text primary key,
  "stepId"    text references public."Step" (id) on delete cascade,
  name        text,
  value       double precision,
  comment     text,
  "createdAt" timestamptz not null default now(),
  "updatedAt" timestamptz not null default now()
);
create index if not exists "Feedback_stepId_idx" on public."Feedback" ("stepId");

-- Triggers and row-level security for every table above.
create or replace trigger users_set_updated_at before update on public."User"
  for each row execute function public.set_updated_at_camel();
create or replace trigger "Step_set_updated_at" before update on public."Step"
  for each row execute function public.set_updated_at_camel();
create or replace trigger "Element_set_updated_at" before update on public."Element"
  for each row execute function public.set_updated_at_camel();
create or replace trigger "Feedback_set_updated_at" before update on public."Feedback"
  for each row execute function public.set_updated_at_camel();
create or replace trigger games_set_updated_at before update on public.games
  for each row execute function public.set_updated_at();
create or replace trigger rulebooks_set_updated_at before update on public.rulebooks
  for each row execute function public.set_updated_at();
create or replace trigger rulebook_chunks_set_updated_at before update on public.rulebook_chunks
  for each row execute function public.set_updated_at();
create or replace trigger chunk_embeddings_set_updated_at before update on public.chunk_embeddings
  for each row execute function public.set_updated_at();
create or replace trigger rulebook_pages_set_updated_at before update on public.rulebook_pages
  for each row execute function public.set_updated_at();
create or replace trigger clarifications_set_updated_at before update on public.clarifications
  for each row execute function public.set_updated_at();

alter table public."User" enable row level security;
alter table public.games enable row level security;
alter table public.rulebooks enable row level security;
alter table public.rulebook_chunks enable row level security;
alter table public.chunk_embeddings enable row level security;
alter table public.rulebook_pages enable row level security;
alter table public.clarifications enable row level security;
alter table public."Thread" enable row level security;
alter table public."Step" enable row level security;
alter table public."Element" enable row level security;
alter table public."Feedback" enable row level security;
