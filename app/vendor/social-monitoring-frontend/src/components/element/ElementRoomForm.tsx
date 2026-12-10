import { forwardRef, useEffect, useImperativeHandle, useState } from "react";

import { Stack, TextField } from "@mui/material";

export interface ElementRoomFormValues {
    room_name: string;
    matrix_room_id: string;
    room_alias: string;
}

export interface ElementRoomFormHandle {
    submit: () => void;
}

interface Props {
    defaultValues: ElementRoomFormValues;
    onValidSubmit: (values: ElementRoomFormValues) => void;
}

const ElementRoomForm = forwardRef<ElementRoomFormHandle, Props>(
    ({ defaultValues, onValidSubmit }, ref) => {
        const [roomName, setRoomName] = useState(defaultValues.room_name);
        const [matrixRoomId, setMatrixRoomId] = useState(defaultValues.matrix_room_id);
        const [roomAlias, setRoomAlias] = useState(defaultValues.room_alias);
        const [touched, setTouched] = useState(false);

        useEffect(() => {
            setRoomName(defaultValues.room_name);
            setMatrixRoomId(defaultValues.matrix_room_id);
            setRoomAlias(defaultValues.room_alias);
            setTouched(false);
        }, [defaultValues]);

        const nameError = touched && roomName.trim() === "";
        const idValue = matrixRoomId.trim();
        const idError =
            touched && (idValue === "" || !/^[!#]/.test(idValue) || /\s/.test(idValue));

        function submit() {
            setTouched(true);
            if (roomName.trim() === "") return;
            if (idValue === "" || !/^[!#]/.test(idValue) || /\s/.test(idValue)) return;
            onValidSubmit({
                room_name: roomName.trim(),
                matrix_room_id: idValue,
                room_alias: roomAlias.trim(),
            });
        }

        useImperativeHandle(ref, () => ({ submit }));

        return (
            <Stack spacing={2} sx={{ pt: 1, minWidth: { xs: "100%", sm: 360 } }}>
                <TextField
                    autoFocus
                    label="Room name"
                    value={roomName}
                    onChange={(e) => setRoomName(e.target.value)}
                    error={nameError}
                    helperText={
                        nameError
                            ? "Room name is required"
                            : "Exactly as shown in the Element room list"
                    }
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
                <TextField
                    label="Matrix room ID"
                    value={matrixRoomId}
                    onChange={(e) => setMatrixRoomId(e.target.value)}
                    error={idError}
                    helperText={
                        idError
                            ? "Must start with ! or # and contain no spaces"
                            : "Matrix room ID (!abc123:matrix.org) or alias (#room:matrix.org)"
                    }
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
                <TextField
                    label="Room alias (optional)"
                    value={roomAlias}
                    onChange={(e) => setRoomAlias(e.target.value)}
                    helperText="e.g. #matrix:matrix.org"
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
            </Stack>
        );
    },
);

export default ElementRoomForm;