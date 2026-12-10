import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import type { Keyword } from "../types/keyword";

type KeywordsResponse =
  | Keyword[]
  | { keywords: Keyword[] };

export async function getKeywords(): Promise<Keyword[]> {
  const response = await api.get<KeywordsResponse>(
    "/api/platforms/reddit/keywords"
  );

  const data = response.data;

  if (Array.isArray(data)) {
    return data;
  }

  if (data && Array.isArray(data.keywords)) {
    return data.keywords;
  }

  throw new Error("Unexpected Reddit keywords API response.");
}

export async function addKeyword(keyword: string) {
  const response = await api.post(
    "/api/platforms/reddit/keywords",
    { keyword }
  );
      if (response.data?.success !== false) {
        await recordTargetAdded("reddit", "keyword", keyword).catch(() => {});
    }
    return response.data;
}

export async function updateKeyword(id: number, keyword: string) {
  const response = await api.put(
    `/api/platforms/reddit/keywords/${id}`,
    { keyword }
  );
  return response.data;
}

export async function deleteKeyword(id: number) {
  const response = await api.delete(
    `/api/platforms/reddit/keywords/${id}`
  );
  return response.data;
}

export async function toggleKeyword(id: number) {
  const response = await api.patch(
    `/api/platforms/reddit/keywords/${id}/toggle`
  );
  return response.data;
}