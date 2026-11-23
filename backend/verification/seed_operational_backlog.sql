INSERT INTO documents (
    document_id, filename, byte_size, status, attempts, dispatch_id, uploaded_at,
    extraction_requested_at, upload_check_at, dispatch_at, lease_expires_at,
    page_count, extraction, error_code
)
SELECT
    gen_random_uuid(),
    'backlog-fixture.pdf',
    1024,
    CASE
        WHEN i <= 9500 THEN 'completed'
        WHEN i <= 9750 OR i > 9975 THEN 'failed'
        WHEN i > 9900 THEN 'processing'
        ELSE 'pending'
    END,
    CASE
        WHEN i <= 9750 OR i > 9825 THEN 1
        ELSE 0
    END,
    gen_random_uuid(),
    transaction_timestamp() - make_interval(days => i % 180),
    transaction_timestamp() - make_interval(days => i % 180),
    CASE WHEN i BETWEEN 9751 AND 9825 THEN transaction_timestamp() + interval '30 seconds' END,
    CASE
        WHEN i BETWEEN 9826 AND 9865 THEN transaction_timestamp() + interval '4 seconds'
        WHEN i BETWEEN 9866 AND 9900 OR i > 9975 THEN transaction_timestamp() + interval '30 seconds'
    END,
    CASE WHEN i BETWEEN 9901 AND 9975 THEN transaction_timestamp() - interval '1 second' END,
    CASE WHEN i <= 9500 THEN 1 END,
    CASE WHEN i <= 9500 THEN
        json_build_object(
            'metadata', json_build_object('title', 'Synthetic backlog document'),
            'pages', json_build_array(json_build_object('page_number', 1, 'text', repeat('Synthetic extraction. ', 48)))
        )
    END,
    CASE WHEN i BETWEEN 9501 AND 9750 OR i > 9975 THEN 'invalid' END
FROM generate_series(1, 10000) AS series(i);

ANALYZE documents;
