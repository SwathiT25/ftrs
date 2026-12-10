# vendor/

`opensearch_ingestion.py` and `10-create-full-article-index.sh` — copied unchanged from the News_Media repo (`opensearch_ingestion.py`, commit
`c6ae0368a553c727c0fedaab86cde31f1d76f4ab`, fork branch `sep/v1.0-gdelt`). It is the script the GDELT pipeline ran as
steps 5 and 8 before collection and indexing were split. `indexer/gdelt.py` imports it and changes only *where the article
rows come from* (the app copy's sanitized `clean.news_articles`), so documents, ids, embeddings and the index mapping stay
exactly what the app reads today.

Do not edit it here. To take a newer version, copy the file again and update the commit above.

`sync_social_satp_opensearch.py` — the `opensearch-sync` feed (embeds social posts and SATP records into `social-posts`
and `satp-v1`), from News_Media `sep/v1.0-gdelt` at `55c915e34b3f2d90bcc9a41fffaf05a124ec64d5` (as imported into
fortress-collectors `lanes/news/upstream/gdelt`). `satp_index_sync.py` — the SATP document builder it loads, from
News_Media `SATP` at `c4a18d64ed2b8073d0bafdaebc381f0c3c038848` (`lanes/news/upstream/satp/scripts`). Both unchanged;
`indexer/social_satp.py` supplies their configuration (Q-X20).
