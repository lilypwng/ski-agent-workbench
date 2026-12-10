-- 北美滑雪研究所｜工作台 Supabase Postgres 建表脚本
-- 在 Supabase SQL Editor 中执行一次即可开启云端多人实时共享

create table if not exists public.posts (
  id text primary key,
  platform text not null,
  date text not null,
  pass text default 'Epic Pass',
  tier text default 'P1',
  resort text default '',
  category text default '',
  product text default '',
  source_badge text default '',
  filename text default '',
  fetch_time text default '',
  validity text default '',
  cover_suggestion text default '',
  cover_image_url text default '',
  title text not null,
  body text not null,
  claimed_by text default '',
  claimed_at text default '',
  metrics_json jsonb default '{}'::jsonb,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

create table if not exists public.intel (
  id text primary key,
  date text not null,
  fetch_time text default '',
  summary text default '',
  resorts_text text default '',
  created_at timestamptz default now()
);

create table if not exists public.virals (
  id text primary key,
  date text not null,
  resort text default '',
  product text default '',
  title text not null,
  metrics_json jsonb default '{}'::jsonb,
  notes text default '',
  images_json jsonb default '[]'::jsonb,
  created_at timestamptz default now()
);

create table if not exists public.scripts (
  id text primary key,
  category text not null,
  title text not null,
  content text not null,
  in_sop boolean default true,
  sort_order bigint default 0,
  created_at timestamptz default now()
);

create table if not exists public.sop_modules (
  id text primary key,
  module_order integer not null,
  title text not null,
  content text not null,
  updated_at timestamptz default now()
);

create table if not exists public.anchors (
  id text primary key,
  enabled boolean default true,
  title text not null,
  content text not null,
  created_at timestamptz default now()
);

create table if not exists public.app_config (
  key text primary key,
  value_json jsonb not null,
  updated_at timestamptz default now()
);
