UPDATE activity SET title = '开始运行' WHERE title = 'Engine run started';

UPDATE activity SET title = REGEXP_REPLACE(title, '^(\d+) new prospect\(s\) sourced$', '发现 \1 家候选企业')
WHERE title ~ '^\d+ new prospect\(s\) sourced$';

UPDATE activity SET title = REGEXP_REPLACE(
  title,
  '^Run complete — (\d+) sourced, (\d+) researched, (\d+) drafted$',
  '本轮完成 · 发现 \1 · 调研 \2 · 草稿 \3'
)
WHERE title ~ '^Run complete — ';

UPDATE activity SET title = REGEXP_REPLACE(title, '^Researched ', '已调研 ')
WHERE title ~ '^Researched ';

UPDATE activity SET title = REGEXP_REPLACE(title, '^Draft ready for ', '草稿就绪 ')
WHERE title ~ '^Draft ready for ';

UPDATE activity SET title = REPLACE(title, 'prospect', '联系人')
WHERE title LIKE '%prospect%';

UPDATE activity SET title = REGEXP_REPLACE(title, ' \(([^)]*)\)$', ' · \1')
WHERE title ~ ' \([^)]*\)$';
