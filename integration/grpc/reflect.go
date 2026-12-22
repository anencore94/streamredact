package grpcdlp

import (
	"fmt"
	"sort"

	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoreflect"
)

const maxReflectDepth = 64

// protoFields maps every populated string and bytes field of a protobuf
// message to a separate Field. Map string keys are also scanned. Nested
// messages, lists and maps are traversed in field-number and key order.
// Unknown fields, non-string scalars and JSON decoding are outside this
// mapping; provide an explicit ExtractFunc when those carry protected text.
func protoFields(msg any) ([]Field, error) {
	if isNil(msg) {
		return nil, errExtract
	}
	m, ok := msg.(proto.Message)
	if !ok {
		return nil, errExtract
	}
	var out []Field
	if err := collectMessage(m.ProtoReflect(), &out, 0); err != nil {
		return nil, err
	}
	return out, nil
}

func collectMessage(m protoreflect.Message, out *[]Field, depth int) error {
	if depth > maxReflectDepth || !m.IsValid() || len(m.GetUnknown()) != 0 || len(*out) > 65536 {
		return errExtract
	}
	var fields []protoreflect.FieldDescriptor
	m.Range(func(fd protoreflect.FieldDescriptor, _ protoreflect.Value) bool {
		fields = append(fields, fd)
		return true
	})
	sort.Slice(fields, func(i, j int) bool {
		return fields[i].Number() < fields[j].Number()
	})
	for _, fd := range fields {
		if err := collectValue(fd, m.Get(fd), out, depth); err != nil {
			return err
		}
	}
	return nil
}

func collectValue(fd protoreflect.FieldDescriptor, v protoreflect.Value, out *[]Field, depth int) error {
	if fd.IsMap() {
		if v.Map().Len() > 65536 {
			return errExtract
		}
		keyDesc, valueDesc := fd.MapKey(), fd.MapValue()
		type mapEntry struct {
			order string
			key   protoreflect.MapKey
		}
		var entries []mapEntry
		v.Map().Range(func(k protoreflect.MapKey, _ protoreflect.Value) bool {
			entries = append(entries, mapEntry{order: fmt.Sprint(k.Interface()), key: k})
			return true
		})
		sort.Slice(entries, func(i, j int) bool {
			return entries[i].order < entries[j].order
		})
		for _, entry := range entries {
			if keyDesc.Kind() == protoreflect.StringKind {
				*out = append(*out, Field{Text: entry.key.Value().String()})
			}
			value := v.Map().Get(entry.key)
			if err := collectSingle(valueDesc, value, out, depth+1); err != nil {
				return err
			}
		}
		return nil
	}
	if fd.IsList() {
		list := v.List()
		if list.Len() > 65536 {
			return errExtract
		}
		for i := 0; i < list.Len(); i++ {
			if err := collectSingle(fd, list.Get(i), out, depth+1); err != nil {
				return err
			}
		}
		return nil
	}
	return collectSingle(fd, v, out, depth)
}

func collectSingle(fd protoreflect.FieldDescriptor, v protoreflect.Value, out *[]Field, depth int) error {
	if len(*out) > 65536 {
		return errExtract
	}
	switch fd.Kind() {
	case protoreflect.StringKind:
		*out = append(*out, Field{Text: v.String()})
	case protoreflect.BytesKind:
		*out = append(*out, Field{Text: string(v.Bytes())})
	case protoreflect.MessageKind, protoreflect.GroupKind:
		return collectMessage(v.Message(), out, depth+1)
	}
	return nil
}
