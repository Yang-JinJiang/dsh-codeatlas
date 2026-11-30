package com.acme.user.mapper;

import org.apache.ibatis.annotations.Mapper;
import java.util.List;

@Mapper
public interface UserMapper {
    List<Object> selectPage(int offset, int size);
    Object selectById(Long id);
    int insertOne(Object dto);
}
