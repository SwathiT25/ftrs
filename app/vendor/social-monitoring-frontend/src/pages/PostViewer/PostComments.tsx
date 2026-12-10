import { useEffect, useState } from "react";
import { Box, Button, CircularProgress, Typography } from "@mui/material";
import { formatDateTime } from "../../utils/dateTime";
import { getPostComments } from "../../services/postViewer";
import type { PostCommentItem } from "../../services/postViewer";

const PAGE = 50;

const CommentNode = ({ c, depth }: { c: PostCommentItem; depth: number }) => {
    const [showTrans, setShowTrans] = useState(false);
    return (
        <Box sx={{ ml: depth * 2.5, pl: depth ? 1.5 : 0, borderLeft: depth ? "2px solid rgba(255,255,255,0.08)" : "none", mb: 1.2 }}>
            <Box sx={{ display: "flex", gap: 1, alignItems: "baseline", flexWrap: "wrap" }}>
                <Typography variant="caption" sx={{ fontWeight: 700 }}>
                    {c.author || "Unknown"}
                </Typography>
                {c.published_at && (
                    <Typography variant="caption" color="text.secondary">
                        {formatDateTime(c.published_at, "utc")}
                    </Typography>
                )}
                {!!c.likes && (
                    <Typography variant="caption" color="text.secondary">
                        👍 {c.likes}
                    </Typography>
                )}
            </Box>
            <Typography variant="body2" sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.5 }}>
                {c.text || "(no text)"}
            </Typography>
            {c.translated_text && (
                <>
                    <Typography
                        variant="caption"
                        color="primary.light"
                        sx={{ cursor: "pointer", fontWeight: 600 }}
                        onClick={() => setShowTrans((v) => !v)}
                    >
                        {showTrans ? "Hide Translation" : "View Translation"}
                    </Typography>
                    {showTrans && (
                        <Typography variant="body2" sx={{ whiteSpace: "pre-wrap", color: "primary.light", mt: 0.3 }}>
                            {c.translated_text}
                        </Typography>
                    )}
                </>
            )}
            {(c.replies || []).map((r, i) => (
                <CommentNode key={`${r.id}-${i}`} c={r} depth={depth + 1} />
            ))}
        </Box>
    );
};

interface Props {
    table: string;
    postId: string | number;
    label: string;
}

const PostComments = ({ table, postId, label }: Props) => {
    const [items, setItems] = useState<PostCommentItem[]>([]);
    const [total, setTotal] = useState(0);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");

    const load = async (offset: number) => {
        setLoading(true);
        setError("");
        try {
            const res = await getPostComments(table, postId, PAGE, offset);
            setItems((prev) => (offset === 0 ? res.items : [...prev, ...res.items]));
            setTotal(res.total);
        } catch (e: any) {
            setError(e?.response?.data?.detail || "Failed to load " + label.toLowerCase());
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        load(0);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [table, postId]);

    return (
        <Box sx={{ mt: 1.5, p: 1.5, borderRadius: 1.5, bgcolor: "rgba(0,0,0,0.25)", border: "1px solid rgba(255,255,255,0.05)", maxHeight: 420, overflowY: "auto" }}>
            {error && <Typography variant="caption" color="error">{error}</Typography>}
            {items.map((c, i) => (
                <CommentNode key={`${c.id}-${i}`} c={c} depth={0} />
            ))}
            {!loading && !error && items.length === 0 && (
                <Typography variant="caption" color="text.secondary">No scraped {label.toLowerCase()} available.</Typography>
            )}
            {loading && <CircularProgress size={18} />}
            {!loading && items.length < total && (
                <Button size="small" onClick={() => load(items.length)}>
                    Load more ({items.length} of {total})
                </Button>
            )}
        </Box>
    );
};

export default PostComments;
