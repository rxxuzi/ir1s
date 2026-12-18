create table books (
  id text primary key,
  title text not null,
  author text not null default '',
  lang text not null default 'en',
  source_sha256 text not null,
  created_at text not null
);

create table chapters (
  book_id text not null references books (id) on delete cascade,
  chapter text not null,
  ord integer not null,
  title text not null,
  translate integer not null default 1 check (translate in (0, 1)),
  summary text,
  summary_model text,
  primary key (book_id, chapter)
);

create table segments (
  id text primary key,
  book_id text not null,
  chapter text not null,
  ord integer not null,
  kind text not null check (kind in ('heading', 'para', 'quote', 'verse', 'note', 'break')),
  src text not null,
  src_hash text not null,
  page_from integer not null,
  page_to integer not null,
  foreign key (book_id, chapter) references chapters (book_id, chapter) on delete cascade
);
create index segments_by_chapter on segments (book_id, chapter, ord);
create index segments_by_hash on segments (src_hash);

create table runs (
  id integer primary key,
  book_id text not null references books (id) on delete cascade,
  stage text not null,
  provider text not null,
  model text not null,
  batch_id text,
  status text not null check (status in ('submitted', 'finished', 'failed')),
  n_requests integer not null default 0,
  cost_usd real not null default 0,
  started_at text not null,
  finished_at text
);

-- segments への外部キーは張らない。structure をやり直して id がずれても、src_hash が同じ行を
-- 翻訳メモリとして使い回すため。行は上書きせず、訳し直すたびに attempt を足す。
create table translations (
  segment_id text not null,
  attempt integer not null,
  src_hash text not null,
  model text not null,
  prompt_ver text not null,
  glossary_ver text not null,
  tgt text,
  status text not null check (status in ('pending', 'done', 'failed', 'flagged', 'accepted')),
  error text,
  in_tokens integer not null default 0,
  out_tokens integer not null default 0,
  cost_usd real not null default 0,
  run_id integer references runs (id),
  created_at text not null,
  primary key (segment_id, attempt)
);
create index translations_by_hash on translations (src_hash, status);

create table qa_findings (
  id integer primary key,
  segment_id text not null,
  attempt integer not null,
  rule text not null,
  detail text not null,
  created_at text not null
);
create index qa_by_segment on qa_findings (segment_id, attempt);

-- いま使う訳文。原文が変わっていない訳のうち、accepted があればその最新、なければ最新。
create view current_translations as
select
  t.segment_id,
  t.attempt,
  t.src_hash,
  t.model,
  t.prompt_ver,
  t.glossary_ver,
  t.tgt,
  t.status,
  t.error,
  t.in_tokens,
  t.out_tokens,
  t.cost_usd,
  t.run_id,
  t.created_at
from translations as t
inner join segments as s on t.segment_id = s.id and t.src_hash = s.src_hash
where
  t.status in ('done', 'flagged', 'accepted')
  and t.attempt = (
    select t2.attempt
    from translations as t2
    where
      t2.segment_id = t.segment_id
      and t2.src_hash = t.src_hash
      and t2.status in ('done', 'flagged', 'accepted')
    order by (t2.status = 'accepted') desc, t2.attempt desc
    limit 1
  );

pragma user_version = 1;
