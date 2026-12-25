-- Database setup for a new Supabase project. Run once in the SQL editor.
-- Safe to run again: existing data is kept.

create table if not exists public.user_preferences (
    user_id     text primary key,            -- Telegram user ID; the bot's upsert relies on this key
    budget      integer not null default 99999,  -- maximum Warmmiete; 99999 = egal
    zimmer      text not null default 'egal' check (zimmer in ('1+', '2+', '3+', 'egal')),
    wbs         boolean not null default false,
    ohne_plattenbau boolean not null default false,  -- true = hide buildings from the Plattenbau years
    active      boolean not null default true,
    modified_at timestamptz not null default now()
);

-- Added later: brings an existing table up to date
alter table public.user_preferences add column if not exists ohne_plattenbau boolean not null default false;

create table if not exists public.seen_listings (
    url        text primary key,             -- listing URL, or 'announce:<date>' for the restart message
    titel      text,
    created_at timestamptz not null default now()  -- the bot never sets this; the daily report filters on it
);

create index if not exists seen_listings_created_at_idx on public.seen_listings (created_at);

-- No policies on purpose: only the service role key, which bypasses row level
-- security, can access the tables. The public anon key can't.
alter table public.user_preferences enable row level security;
alter table public.seen_listings enable row level security;

grant select, insert, update, delete on public.user_preferences, public.seen_listings to service_role;
