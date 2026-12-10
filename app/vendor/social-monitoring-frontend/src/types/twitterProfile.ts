export interface TwitterProfile {
    id: number;
    username: string;
    enabled: boolean;
    total_posts: number;
    latest_post: string | null;
    last_scraped_at: string | null;
    posts_last_run: number | null;
}