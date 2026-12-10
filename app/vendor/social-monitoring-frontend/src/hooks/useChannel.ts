import { useQuery } from "@tanstack/react-query";

import { getChannels } from "../services/channels";

export function useChannels() {

    return useQuery({

        queryKey: ["channels"],

        queryFn: getChannels,

    });

}