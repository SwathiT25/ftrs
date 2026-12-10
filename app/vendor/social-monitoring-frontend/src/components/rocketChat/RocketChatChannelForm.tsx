import { forwardRef, useEffect, useImperativeHandle, useState } from "react";

import { Stack, TextField } from "@mui/material";

export interface RocketChatChannelFormValues {
    name: string;
    channel_id: string;
}

export interface RocketChatChannelFormHandle {
    submit: () => void;
}

interface Props {
    defaultValues: RocketChatChannelFormValues;
    onValidSubmit: (values: RocketChatChannelFormValues) => void;
}

const RocketChatChannelForm = forwardRef<RocketChatChannelFormHandle, Props>(
    ({ defaultValues, onValidSubmit }, ref) => {
        const [name, setName] = useState(defaultValues.name);
        const [channelId, setChannelId] = useState(defaultValues.channel_id);
        const [touched, setTouched] = useState(false);

        useEffect(() => {
            setName(defaultValues.name);
            setChannelId(defaultValues.channel_id);
            setTouched(false);
        }, [defaultValues]);

        const nameError = touched && name.trim() === "";
        const idError = touched && channelId.trim() === "";

        function submit() {
            setTouched(true);
            if (name.trim() === "" || channelId.trim() === "") return;
            onValidSubmit({
                name: name.trim(),
                channel_id: channelId.trim(),
            });
        }

        useImperativeHandle(ref, () => ({ submit }));

        return (
            <Stack spacing={2} sx={{ pt: 1, minWidth: { xs: "100%", sm: 360 } }}>
                <TextField
                    autoFocus
                    label="Channel name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    error={nameError}
                    helperText={nameError ? "Channel name is required" : " "}
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
                <TextField
                    label="Channel ID (rid)"
                    value={channelId}
                    onChange={(e) => setChannelId(e.target.value)}
                    error={idError}
                    helperText={
                        idError
                            ? "Channel ID is required"
                            : "The Rocket.Chat room id, e.g. WaDBWPboXQsuvmDYd"
                    }
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
            </Stack>
        );
    },
);

export default RocketChatChannelForm;
