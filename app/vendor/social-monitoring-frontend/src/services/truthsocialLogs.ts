import api from "./api";

export async function getLogs(

    pipeline: string,

    year?: string,

    month?: string,

    day?: string,

    hour?: string,

    level?: string,

    search?: string,

    page = 1,

) {

    const response = await api.get(

        "/api/platforms/truthsocial/logs",

        {

            params: {

                pipeline,

                year,

                month,

                day: day || undefined,

                hour:

                    hour

                        ? Number(hour)

                        : undefined,

                level:

                    level === "ALL"

                        ? undefined

                        : level,

                search:

                    search?.trim()

                        ? search.trim()

                        : undefined,

                page,

            }

        }

    );

    return response.data;

}

export async function getLogMetadata() {

    const response = await api.get(

        "/api/platforms/truthsocial/logs/metadata"

    );

    return response.data;

}
