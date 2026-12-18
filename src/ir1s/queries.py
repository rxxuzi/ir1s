"""翻訳の工程 (:mod:`ir1s.translate`) が使う SQL。値はすべてプレースホルダで渡す。"""

NEEDING = """
select
  s.id,
  s.chapter,
  s.ord,
  s.kind,
  s.src,
  s.src_hash
from segments as s
inner join chapters as c on s.book_id = c.book_id and s.chapter = c.chapter
where
  s.book_id = :book
  and c.translate = 1
  and s.kind != 'break'
  and (:chapter is null or s.chapter = :chapter)
  and not exists (
    select 1
    from translations as t
    where
      t.segment_id = s.id
      and t.src_hash = s.src_hash
      and (t.model != 'fake' or :model = 'fake')
      and (
        t.status in ('pending', 'accepted')
        or (
          t.status in ('done', 'flagged')
          and (t.status = 'done' or :retry = 0)
          and (
            :refresh = 0
            or (t.prompt_ver = :prompt_ver and t.glossary_ver = :glossary_ver)
          )
        )
      )
  )
  and (
    select count(*)
    from translations as t
    where t.segment_id = s.id and t.src_hash = s.src_hash and t.status = 'failed'
  ) < :max_failed
order by c.ord, s.ord
limit :limit
"""
MEMORY_HIT = """
select
  model,
  prompt_ver,
  glossary_ver,
  tgt,
  status
from translations
where src_hash = ? and status in ('done', 'accepted') and tgt is not null and model != 'fake'
order by (status = 'accepted') desc, created_at desc
limit 1
"""
INSERT_COPY = """
insert into
  translations
  (segment_id, attempt, src_hash, model, prompt_ver, glossary_ver, tgt, status, created_at)
values (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
INSERT_RUN = """
insert into runs (book_id, stage, provider, model, status, n_requests, started_at)
values (?, 'translate', ?, ?, 'submitted', ?, ?)
"""
INSERT_PENDING = """
insert into
  translations
  (segment_id, attempt, src_hash, model, prompt_ver, glossary_ver, status, run_id, created_at)
values (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
"""
OPEN_RUNS = """
select
  id,
  model,
  batch_id,
  n_requests,
  started_at
from runs
where book_id = ? and stage = 'translate' and status = 'submitted' and provider = ?
order by id
"""
STORE_RESULT = """
update translations
set
  tgt = :tgt,
  status = :status,
  error = :error,
  in_tokens = :in_tokens,
  out_tokens = :out_tokens,
  cost_usd = :cost
where segment_id = :segment_id and attempt = :attempt and run_id = :run_id and status = 'pending'
"""
FAIL_MISSING = """
update translations
set status = 'failed', error = 'missing'
where run_id = ? and status = 'pending'
"""
